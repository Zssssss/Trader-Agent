/**
 * Trader-Archives AI 网关 · Cloudflare Worker 版
 * 行为对齐线上 Vercel Edge 网关（见 ../GATEWAY_REVERSE.md）：
 *   Origin 白名单回显 / messages ≤ 6 / 单一 system / prompt 指纹 / 12 次每分钟 / SSE 流式
 *
 * 部署：Cloudflare Dashboard → Workers & Pages → 创建 Worker → 粘贴本文件 → 绑定环境变量
 *
 * 环境变量（Settings → Variables）
 *   LLM_BASE_URL   OpenAI 兼容地址，如 https://api.deepseek.com/v1 或 https://generativelanguage.googleapis.com/v1beta/openai
 *   LLM_API_KEY    服务商密钥（勾选 Encrypt）
 *   LLM_MODEL      模型 id，如 deepseek-chat / gemini-2.0-flash
 *   ALLOWED_ORIGINS 允许的来源，逗号分隔，如 https://zssssss.github.io,http://localhost:8787
 *   PROMPT_SHA256  可选。允许的 system prompt 指纹，逗号分隔；留空则不做校验（不建议公网留空）
 *   RATE_LIMIT     可选，每 IP 每分钟上限，默认 12
 */

const MAX_MESSAGES = 6;
const MAX_TOKENS = 960;

const hits = new Map();

function json(status, obj) {
  return new Response(JSON.stringify(obj), {
    status,
    headers: { "Content-Type": "application/json; charset=utf-8" },
  });
}

function cors(origin, allowed) {
  if (!origin || !allowed.includes(origin)) return {};
  return {
    "Access-Control-Allow-Origin": origin,
    "Vary": "Origin, Referer",
  };
}

async function sha256(text) {
  const buf = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text));
  return [...new Uint8Array(buf)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

function rateLimited(ip, limit) {
  const now = Date.now();
  const arr = (hits.get(ip) || []).filter((t) => now - t < 60000);
  if (arr.length >= limit) {
    hits.set(ip, arr);
    return true;
  }
  arr.push(now);
  hits.set(ip, arr);
  if (hits.size > 5000) hits.clear();
  return false;
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.pathname !== "/api/chat") return json(404, { error: "not found" });

    const origin = request.headers.get("Origin") || "";
    const allowed = String(env.ALLOWED_ORIGINS || "")
      .split(",")
      .map((s) => s.trim().replace(/\/$/, ""))
      .filter(Boolean);

    if (!origin || !allowed.includes(origin)) {
      return json(403, { error: "Origin not allowed" });
    }
    const ch = cors(origin, allowed);

    if (request.method === "OPTIONS") {
      return new Response(null, {
        status: 204,
        headers: {
          ...ch,
          "Access-Control-Allow-Headers": "Content-Type, X-Turnstile-Token",
          "Access-Control-Allow-Methods": "POST, OPTIONS",
          "Access-Control-Max-Age": "86400",
          "Cache-Control": "no-store",
        },
      });
    }
    if (request.method !== "POST") return json(405, { error: "Method not allowed" });

    const limit = Number(env.RATE_LIMIT || 12);
    const ip = request.headers.get("CF-Connecting-IP") || "unknown";
    if (rateLimited(ip, limit)) {
      return json(429, { error: "Too many requests, slow down.", code: "RATE_LIMITED" });
    }

    let body;
    try {
      body = await request.json();
    } catch {
      return new Response(JSON.stringify({ error: "Invalid JSON body" }), {
        status: 400,
        headers: { "Content-Type": "application/json; charset=utf-8", ...ch },
      });
    }

    const messages = body.messages;
    if (!Array.isArray(messages) || messages.length === 0 || messages.length > MAX_MESSAGES) {
      return new Response(
        JSON.stringify({
          error: `messages must be a non-empty array with at most ${MAX_MESSAGES} items`,
          code: "INVALID_MESSAGES",
        }),
        { status: 400, headers: { "Content-Type": "application/json; charset=utf-8", ...ch } }
      );
    }

    const roles = new Set(["system", "user", "assistant"]);
    for (const m of messages) {
      if (!m || typeof m !== "object" || !roles.has(m.role) || typeof m.content !== "string") {
        return new Response(
          JSON.stringify({
            error: "Each message must have a valid role (system, user, assistant) and string content.",
            code: "INVALID_MESSAGE_FORMAT",
          }),
          { status: 400, headers: { "Content-Type": "application/json; charset=utf-8", ...ch } }
        );
      }
    }

    const systems = messages.filter((m) => m.role === "system");
    if (systems.length !== 1) {
      return new Response(
        JSON.stringify({
          error: "Exactly one authorized system message is required.",
          code: "INVALID_SYSTEM_PROMPT",
        }),
        { status: 400, headers: { "Content-Type": "application/json; charset=utf-8", ...ch } }
      );
    }

    const allowedHashes = String(env.PROMPT_SHA256 || "")
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean);
    if (allowedHashes.length) {
      const h = await sha256(systems[0].content);
      if (!allowedHashes.includes(h)) {
        return new Response(
          JSON.stringify({ error: "Unauthorized system prompt", code: "INVALID_SYSTEM_PROMPT" }),
          { status: 403, headers: { "Content-Type": "application/json; charset=utf-8", ...ch } }
        );
      }
    }

    const maxTokens = Math.min(Number(body.max_tokens) || 800, MAX_TOKENS);
    const upstream = `${String(env.LLM_BASE_URL).replace(/\/$/, "")}/chat/completions`;

    let resp;
    try {
      resp = await fetch(upstream, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${env.LLM_API_KEY}`,
        },
        body: JSON.stringify({
          model: env.LLM_MODEL,
          messages,
          temperature: typeof body.temperature === "number" ? body.temperature : 0.2,
          max_tokens: maxTokens,
          stream: body.stream !== false,
        }),
      });
    } catch (e) {
      return new Response(
        JSON.stringify({ error: "Upstream unreachable", detail: String(e).slice(0, 200) }),
        { status: 502, headers: { "Content-Type": "application/json; charset=utf-8", ...ch } }
      );
    }

    if (!resp.ok) {
      const detail = (await resp.text()).slice(0, 400);
      return new Response(JSON.stringify({ error: `Upstream ${resp.status}`, detail }), {
        status: 502,
        headers: { "Content-Type": "application/json; charset=utf-8", ...ch },
      });
    }

    return new Response(resp.body, {
      status: 200,
      headers: {
        ...ch,
        "Content-Type": "text/event-stream; charset=utf-8",
        "Cache-Control": "no-cache, no-store",
        "X-Accel-Buffering": "no",
      },
    });
  },
};
