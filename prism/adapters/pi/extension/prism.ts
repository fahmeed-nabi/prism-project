/**
 * Prism adapter for Pi (TypeScript side).
 *
 * Load with `pi -e <path>/prism.ts`. Each tool event is forwarded to the Python bridge
 * (`python -m prism.adapters.pi.bridge`), which runs the same Prism modules as the Claude Code
 * adapter. Environment (set by the Prism launcher):
 *   PRISM_PYTHON       Python interpreter with prism installed
 *   PRISM_GATEWAY_URL  gateway base URL incl. /run/<run_id>; routes the anthropic provider through it
 *   PRISM_RUN_ID, PRISM_DB, PRISM_CONFIG, PRISM_TASK   read by the bridge
 */
import { spawnSync } from "node:child_process";

type Json = Record<string, unknown>;

const PYTHON = process.env.PRISM_PYTHON || "python";

function bridge(payload: Json): Json {
  const r = spawnSync(PYTHON, ["-m", "prism.adapters.pi.bridge"], {
    input: JSON.stringify(payload),
    encoding: "utf8",
    maxBuffer: 256 * 1024 * 1024,
    windowsHide: true,
  });
  if (r.status !== 0 || !r.stdout) return {};
  try {
    return JSON.parse(r.stdout) as Json;
  } catch {
    return {};
  }
}

function textOf(content: unknown): string {
  if (!Array.isArray(content)) return "";
  return content
    .filter((c: any) => c && c.type === "text")
    .map((c: any) => String(c.text ?? ""))
    .join("\n");
}

export default function (pi: any) {
  if (process.env.PRISM_GATEWAY_URL) {
    pi.registerProvider("anthropic", { baseUrl: process.env.PRISM_GATEWAY_URL });
  }

  pi.on("tool_call", async (event: any, ctx: any) => {
    const out = bridge({
      event: "tool_call",
      tool: event.toolName,
      call_id: event.toolCallId,
      input: event.input,
      cwd: ctx?.cwd,
    });
    if (out.block) return { block: true, reason: String(out.reason ?? "") };
    if (out.input && typeof out.input === "object") {
      for (const k of Object.keys(event.input)) delete event.input[k];
      Object.assign(event.input, out.input);
    }
    return undefined;
  });

  pi.on("tool_result", async (event: any, ctx: any) => {
    const out = bridge({
      event: "tool_result",
      tool: event.toolName,
      call_id: event.toolCallId,
      input: event.input,
      text: textOf(event.content),
      is_error: Boolean(event.isError),
      full_output_path: event.details?.fullOutputPath ?? null,
      cwd: ctx?.cwd,
    });
    if (typeof out.text === "string") return { content: [{ type: "text", text: out.text }] };
    return undefined;
  });

  pi.registerTool({
    name: "prism_expand",
    label: "Prism expand",
    description:
      "Retrieve content that Prism shortened or hid. Pass the ref shown in a placeholder " +
      "(e.g. ref_ab12cd34ef). Optionally pass `lines` as 'START-END' (1-based) for a line range, " +
      "or `query` to get only the most relevant sections. With neither, returns the full original.",
    // Plain JSON Schema (TypeBox schemas are JSON Schema at runtime).
    parameters: {
      type: "object",
      properties: {
        ref: { type: "string", description: "Reference id, e.g. ref_ab12cd34ef" },
        lines: { type: "string", description: "Optional line range START-END" },
        query: { type: "string", description: "Optional search terms" },
      },
      required: ["ref"],
    },
    async execute(_id: string, params: any) {
      const out = bridge({ event: "expand", ...params });
      return { content: [{ type: "text", text: String(out.text ?? "") }], details: {} };
    },
  });
}
