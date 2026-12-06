import { NextRequest, NextResponse } from "next/server";

const UPSTREAM_TIMEOUT_MS = 30_000;
const HOP_BY_HOP_HEADERS = new Set([
  "connection",
  "keep-alive",
  "proxy-authenticate",
  "proxy-authorization",
  "te",
  "trailer",
  "transfer-encoding",
  "upgrade",
  "host",
  "content-length",
]);

function getUpstreamBaseUrl(): string {
  const raw =
    process.env.API_URL ||
    process.env.NEXT_PUBLIC_API_URL ||
    "http://localhost:8000";
  return raw.replace(/\/+$/, "");
}

async function handleProxy(
  req: NextRequest,
  context: { params: Promise<{ path: string[] }> }
): Promise<NextResponse> {
  const { path } = await context.params;
  if (!Array.isArray(path) || path.some((segment) => segment === "..")) {
    return NextResponse.json({ detail: "Invalid API path" }, { status: 400 });
  }

  const upstreamPath = path.map((segment) => encodeURIComponent(segment)).join("/");
  const targetUrl = `${getUpstreamBaseUrl()}/${upstreamPath}${req.nextUrl.search}`;

  const forwardHeaders = new Headers();
  req.headers.forEach((value, key) => {
    if (!HOP_BY_HOP_HEADERS.has(key.toLowerCase())) {
      forwardHeaders.set(key, value);
    }
  });

  const serverApiKey = process.env.API_KEY?.trim();
  if (serverApiKey) {
    forwardHeaders.set("X-API-Key", serverApiKey);
  }

  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), UPSTREAM_TIMEOUT_MS);

  try {
    const hasBody = !["GET", "HEAD"].includes(req.method.toUpperCase());
    const body = hasBody ? await req.arrayBuffer() : undefined;

    const upstreamRes = await fetch(targetUrl, {
      method: req.method,
      headers: forwardHeaders,
      body,
      signal: controller.signal,
      cache: "no-store",
    });

    const responseHeaders = new Headers();
    const passthrough = [
      "content-type",
      "content-disposition",
      "cache-control",
    ];
    for (const headerName of passthrough) {
      const val = upstreamRes.headers.get(headerName);
      if (val) {
        responseHeaders.set(headerName, val);
      }
    }

    const payload = await upstreamRes.arrayBuffer();
    return new NextResponse(payload, {
      status: upstreamRes.status,
      headers: responseHeaders,
    });
  } catch {
    return NextResponse.json(
      { detail: "Upstream API unreachable" },
      { status: 502 }
    );
  } finally {
    clearTimeout(timer);
  }
}

export const GET = handleProxy;
export const POST = handleProxy;
export const PUT = handleProxy;
export const PATCH = handleProxy;
export const DELETE = handleProxy;
