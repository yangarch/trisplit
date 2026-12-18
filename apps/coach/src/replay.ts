/** Private before/after review without touching the live queue or notifications. */
import fs from 'fs';
import path from 'path';
import { analyze, buildPrompt } from './services/analysis';
import { analyzeCommentary, commentaryRequest } from './services/commentary';
import { validateBundle } from './types/workout';
import { createModelRequest, modelConfig } from './services/modelProvider';

async function main(): Promise<void> {
  const [input, output, ...flags] = process.argv.slice(2);
  if (!input || !output || flags.some(flag => flag !== '--analyze' && flag !== '--commentary'))
    throw new Error('Usage: replay PRIVATE_INPUT_JSON PRIVATE_RESULT_JSON [--commentary] [--analyze]');
  const data = JSON.parse(fs.readFileSync(input, 'utf8'));
  const commentary = flags.includes('--commentary');
  if (path.resolve(input) === path.resolve(output)) throw new Error('Output must differ from input');
  if (fs.existsSync(output)) throw new Error('Output already exists');
  if (!commentary) validateBundle(data);
  const prompt = commentary ? commentaryRequest(data).prompt : buildPrompt(data);
  const config = flags.includes('--analyze') ? modelConfig(process.env) : null;
  const request = config ? createModelRequest(config, process.env) : null;
  let rawReply: string | undefined;
  let usage: Awaited<ReturnType<NonNullable<typeof request>>>['usage'] = null;
  const captureUsage = request ? (async (...args: Parameters<typeof request>) => {
    const reply = await request(...args);
    usage = reply.usage;
    if (commentary) rawReply = reply.text;
    return reply;
  }) : null;
  const result = captureUsage ? await (commentary ? analyzeCommentary(data, captureUsage) : analyze(data, captureUsage))
    .catch(error => {
      if (!commentary || !usage) throw error;
      return { text: null, usage, validation_error: error instanceof Error && [
        'Invalid commentary response', 'Unsupported commentary number', 'Repeated commentary filler',
      ].includes(error.message) ? error.message : 'Invalid commentary response' };
    }) : null;
  const outputData = {
    activity_id: commentary ? null : data.activity.id,
    prompt,
    provider: config?.provider ?? null,
    model: config?.model ?? null,
    usage: result?.usage ?? null,
    analysis: result?.text ?? null,
    ...(result && 'paragraphs' in result ? { paragraphs: result.paragraphs } : {}),
    ...(result && 'insight' in result ? { insight: result.insight } : {}),
    ...(result && 'validation_error' in result ? { validation_error: result.validation_error, rejected_reply: rawReply } : {}),
  };
  fs.mkdirSync(path.dirname(output), { recursive: true, mode: 0o700 });
  fs.writeFileSync(output, JSON.stringify(outputData, null, 2) + '\n', { mode: 0o600, flag: 'wx' });
  console.log(JSON.stringify({ activity_id: outputData.activity_id, analyzed: !!config }));
}

void main().catch((error: unknown) => {
  const safeMessages = ['Invalid structured analysis', 'Missing structured analysis', 'Incomplete analysis',
    'Invalid structured observations', 'Invalid structured interpretation', 'Invalid structured question',
    'Missing historical interpretation',
    'Missing swim section interpretation',
    'Missing primary section interpretation',
    'Invalid commentary evidence', 'Invalid commentary response', 'Unsupported commentary number', 'Repeated commentary filler',
    'Output already exists', 'Missing ANTHROPIC_API_KEY', 'Missing OPENAI_API_KEY',
    'Missing COACH_MODEL', 'Invalid COACH_PROVIDER', 'COACH_MODEL does not match COACH_PROVIDER'];
  const detail = error instanceof Error && safeMessages.includes(error.message) ? error.message : 'details withheld';
  const status = error && typeof error === 'object' && 'status' in error && typeof error.status === 'number' ? error.status : null;
  console.error(JSON.stringify({ event: 'private_replay_failed', detail, http_status: status }));
  process.exitCode = 1;
});
