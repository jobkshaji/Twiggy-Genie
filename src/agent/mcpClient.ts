import { Client } from '@modelcontextprotocol/sdk/client/index.js';
import { StreamableHTTPClientTransport } from '@modelcontextprotocol/sdk/client/streamableHttp.js';

export interface ToolCallResult {
  ok: boolean;
  data?: any;
  error?: string;
  text: string;
}

/** Thin MCP client: the agent (and the eval harness) talk to Twiggy only through MCP tools. */
export class McpToolClient {
  private constructor(
    private client: Client,
    private transport: StreamableHTTPClientTransport,
  ) {}

  static async connect(baseUrl: string, token: string): Promise<McpToolClient> {
    const transport = new StreamableHTTPClientTransport(new URL(`${baseUrl.replace(/\/$/, '')}/mcp`), {
      requestInit: { headers: { Authorization: `Bearer ${token}` } },
    });
    const client = new Client({ name: 'twiggy-genie-agent', version: '1.0.0' });
    await client.connect(transport);
    return new McpToolClient(client, transport);
  }

  async listTools() {
    const res = await this.client.listTools();
    return res.tools;
  }

  async call(name: string, args: Record<string, unknown> = {}): Promise<ToolCallResult> {
    try {
      const res: any = await this.client.callTool({ name, arguments: args });
      const text = Array.isArray(res.content)
        ? res.content
            .filter((c: any) => c.type === 'text')
            .map((c: any) => c.text)
            .join('\n')
        : '';
      if (res.isError) {
        return { ok: false, error: text || 'Tool error', text };
      }
      if (res.structuredContent) {
        return { ok: true, data: res.structuredContent, text };
      }
      try {
        return { ok: true, data: JSON.parse(text), text };
      } catch {
        return { ok: true, data: null, text };
      }
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      return { ok: false, error: msg, text: msg };
    }
  }

  async close() {
    try {
      await this.transport.close();
      await this.client.close();
    } catch {
      // ignore close errors
    }
  }
}
