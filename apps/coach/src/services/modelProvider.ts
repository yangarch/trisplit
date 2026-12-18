type Provider = 'anthropic' | 'openai';

interface ModelConfig {
  provider: Provider;
  model: string;
}

interface Usage {
  input_tokens: number;
  output_tokens: number;
  cached_input_tokens: number;
  cache_creation_input_tokens: number;
}

interface ModelResponse {
  text: string;
  usage: Usage | null;
}

export type ModelRequest = (prompt: string, schema?: Record<string, unknown>) => Promise<ModelResponse>;

export function modelConfig(env: NodeJS.ProcessEnv): ModelConfig {
  const provider = env.COACH_PROVIDER?.trim() || 'anthropic';
  if (provider !== 'anthropic' && provider !== 'openai') throw new Error('Invalid COACH_PROVIDER');
  const model = env.COACH_MODEL?.trim() || (provider === 'anthropic' ? 'claude-sonnet-4-6' : '');
  if (!model) throw new Error('Missing COACH_MODEL');
  if ((provider === 'anthropic') !== model.startsWith('claude-')) {
    throw new Error('COACH_MODEL does not match COACH_PROVIDER');
  }
  return { provider, model };
}

function tokenCount(value: unknown): number | null {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0 ? value : null;
}

function usageFrom(provider: Provider, usage?: {
  input_tokens?: number;
  output_tokens?: number;
  cache_read_input_tokens?: number;
  cache_creation_input_tokens?: number;
  input_tokens_details?: { cached_tokens?: number };
}): Usage | null {
  const input = tokenCount(usage?.input_tokens);
  const output = tokenCount(usage?.output_tokens);
  if (input === null || output === null) return null;
  const anthropic = provider === 'anthropic';
  const cached = tokenCount(anthropic ? usage?.cache_read_input_tokens : usage?.input_tokens_details?.cached_tokens) ?? 0;
  const created = anthropic ? tokenCount(usage?.cache_creation_input_tokens) ?? 0 : 0;
  return {
    input_tokens: anthropic ? input + cached + created : input,
    output_tokens: output,
    cached_input_tokens: cached,
    cache_creation_input_tokens: created,
  };
}

interface OutputPart {
  type: string;
  text?: string;
}

interface ResponseBody {
  stop_reason?: string;
  content?: OutputPart[];
  status?: string;
  output?: { type: string; status?: string; content?: OutputPart[] }[];
  usage?: Parameters<typeof usageFrom>[1];
}

export function createModelRequest(
  config: ModelConfig, env: NodeJS.ProcessEnv, fetchModel: typeof fetch = fetch,
): ModelRequest {
  const anthropic = config.provider === 'anthropic';
  const keyName = anthropic ? 'ANTHROPIC_API_KEY' : 'OPENAI_API_KEY';
  const key = env[keyName]?.trim();
  if (!key) throw new Error('Missing ' + keyName);

  return async (prompt, schema) => {
    const format = schema && { type: 'json_schema', schema };
    const response = await fetchModel(
      anthropic ? 'https://api.anthropic.com/v1/messages' : 'https://api.openai.com/v1/responses',
      {
        method: 'POST',
        headers: anthropic
          ? { 'content-type': 'application/json', 'x-api-key': key, 'anthropic-version': '2023-06-01' }
          : { 'content-type': 'application/json', authorization: 'Bearer ' + key },
        body: JSON.stringify(anthropic ? {
          model: config.model,
          max_tokens: config.model === 'claude-sonnet-4-6' ? (schema ? 1400 : 800) : 4096,
          messages: [{ role: 'user', content: prompt }],
          ...(format ? { output_config: { format } } : {}),
        } : {
          model: config.model,
          input: prompt,
          max_output_tokens: 4096,
          store: false,
          ...(format ? { text: { format: { ...format, name: 'workout_analysis', strict: true } } } : {}),
        }),
        redirect: 'error',
        signal: AbortSignal.timeout(60_000),
      },
    );
    if (!response.ok) throw Object.assign(new Error('Model API request failed'), { status: response.status });

    const result = await response.json() as ResponseBody;
    if (anthropic ? result.stop_reason !== 'end_turn' : result.status !== 'completed') {
      throw new Error('Incomplete analysis');
    }
    const parts = anthropic ? result.content : result.output
      ?.filter(item => item.type === 'message' && item.status === 'completed')
      .flatMap(item => item.content ?? []);
    if (parts?.some(part => part.type === 'refusal')) throw new Error('Incomplete analysis');
    const text = (parts ?? []).filter(part => part.type === (anthropic ? 'text' : 'output_text')
        && typeof part.text === 'string').map(part => part.text).join('\n').trim();
    if (!text) throw new Error('Incomplete analysis');
    return { text, usage: usageFrom(config.provider, result.usage) };
  };
}
