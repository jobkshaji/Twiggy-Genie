import { signToken } from '../auth.js';
import { llmConfig, PORT } from '../config.js';
import { getUsual } from '../commerce.js';
import { db, newId, saveDb, type ChatSession, type User } from '../db.js';
import { runLlmAgent } from './llm.js';
import { McpToolClient } from './mcpClient.js';
import { runPlanner, type Emit, type PlannerResult } from './planner.js';

export interface ChatResult {
  session_id: string;
  reply: string;
  engine: string;
  tool_calls: PlannerResult['tool_calls'];
  pending: ChatSession['pending'];
  preview?: any;
  order?: any;
  usage?: { prompt_tokens: number; completion_tokens: number; total_tokens: number };
}

export function internalBaseUrl(): string {
  return process.env.INTERNAL_BASE_URL || `http://127.0.0.1:${PORT}`;
}

export function getOrCreateSession(user: User, sessionId?: string): ChatSession {
  const d = db();
  if (sessionId) {
    const s = d.sessions[sessionId];
    if (s && s.user_id === user.id) return s;
  }
  const s: ChatSession = {
    id: newId('chat'),
    user_id: user.id,
    messages: [],
    pending: null,
    last_preview: null,
    updated_at: new Date().toISOString(),
  };
  d.sessions[s.id] = s;
  saveDb();
  return s;
}

/** Estimate LLM cost in rupees. Zero unless prices are configured. */
function estimateCost(usage?: { prompt_tokens: number; completion_tokens: number }, model = 'rules'): number {
  if (!usage) return 0;
  const inPrice = Number(process.env.LLM_PRICE_IN_PER_M || 0); // ₹ per 1M input tokens
  const outPrice = Number(process.env.LLM_PRICE_OUT_PER_M || 0); // ₹ per 1M output tokens
  if (!inPrice && !outPrice) return 0;
  return (usage.prompt_tokens * inPrice + usage.completion_tokens * outPrice) / 1_000_000;
}

export async function handleChat(params: {
  user: User;
  session: ChatSession;
  message: string;
  emit: Emit;
}): Promise<ChatResult> {
  const { user, session, emit } = params;
  let { message } = params;
  // Preference memory (G2): "my usual" repeats the dish this user orders most.
  if (/^(?:my|the)\s+usual\b|\b(?:same as last time|order the usual|repeat my last order)\b/i.test(message.trim())) {
    const usual = getUsual(user.id);
    if (usual) message = `order ${usual.name} from ${usual.restaurant_name}`;
  }
  const cfg = llmConfig();
  let client: McpToolClient | null = null;
  try {
    client = await McpToolClient.connect(internalBaseUrl(), tokenForUser(user));
  } catch (err) {
    const msg = err instanceof Error ? err.message : String(err);
    return {
      session_id: session.id,
      reply: `I cannot reach the Twiggy tools right now (${msg}). Please try again.`,
      engine: 'error',
      tool_calls: [],
      pending: session.pending,
    };
  }

  let engine: string = cfg.enabled ? `llm:${cfg.provider}:${cfg.model}` : 'rules';
  let outcome: PlannerResult & { usage?: any };

  try {
    if (cfg.enabled) {
      emit('status', { engine });
      try {
        outcome = await runLlmAgent(client, user, session, message, emit);
      } catch (err) {
        // Fall back to the deterministic planner if the LLM is down.
        emit('status', { engine: 'rules-fallback', error: err instanceof Error ? err.message : String(err) });
        engine = 'rules-fallback';
        outcome = await runPlanner(client, user, session, message, emit);
      }
    } else {
      emit('status', { engine: 'rules' });
      outcome = await runPlanner(client, user, session, message, emit);
    }
  } finally {
    await client.close();
  }

  const now = new Date().toISOString();
  session.messages.push({ role: 'user', content: message, at: now });
  session.messages.push({ role: 'assistant', content: outcome.reply, at: now });
  session.updated_at = now;
  if (session.messages.length > 60) session.messages = session.messages.slice(-60);
  saveDb();

  // Chunked delivery of the reply text over SSE.
  const chunks = outcome.reply.match(/[\s\S]{1,28}/g) || [outcome.reply];
  for (const chunk of chunks) emit('delta', { text: chunk });

  const result: ChatResult = {
    session_id: session.id,
    reply: outcome.reply,
    engine,
    tool_calls: outcome.tool_calls,
    pending: session.pending,
    preview: outcome.preview,
    order: outcome.order,
    usage: (outcome as any).usage,
  };
  emit('done', result as unknown as Record<string, unknown>);
  return result;
}

// The chat agent authenticates to the MCP endpoint with the user's own bearer token.
function tokenForUser(user: User): string {
  return signToken(user.id, 300);
}

export { estimateCost };
