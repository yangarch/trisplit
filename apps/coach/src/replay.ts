/** Private before/after review without touching the live queue or notifications. */
import fs from 'fs';
import path from 'path';
import { analyze, buildPrompt } from './services/analysis';
import { validateBundle } from './types/workout';

async function main(): Promise<void> {
  const [input, output, mode] = process.argv.slice(2);
  if (!input || !output || (mode !== undefined && mode !== '--analyze'))
    throw new Error('Usage: replay PRIVATE_BUNDLE_JSON PRIVATE_RESULT_JSON [--analyze]');
  const bundle = JSON.parse(fs.readFileSync(input, 'utf8'));
  validateBundle(bundle);
  if (path.resolve(input) === path.resolve(output)) throw new Error('Output must differ from input');
  if (fs.existsSync(output)) throw new Error('Output already exists');
  const model = process.env.COACH_MODEL || 'claude-sonnet-4-6';
  const result = { activity_id: bundle.activity.id, prompt: buildPrompt(bundle),
    model: mode ? model : null, analysis: null as string | null };
  if (mode) {
    const key = process.env.ANTHROPIC_API_KEY;
    if (!key) throw new Error('Missing ANTHROPIC_API_KEY');
    result.analysis = await analyze(bundle, key, model);
  }
  fs.mkdirSync(path.dirname(output), { recursive: true, mode: 0o700 });
  fs.writeFileSync(output, JSON.stringify(result, null, 2) + '\n', { mode: 0o600, flag: 'wx' });
  console.log(JSON.stringify({ activity_id: result.activity_id, analyzed: !!mode }));
}

void main().catch((error: unknown) => {
  const safeMessages = ['Invalid structured analysis', 'Missing structured analysis', 'Incomplete analysis',
    'Invalid structured observations', 'Invalid structured interpretation', 'Invalid structured question',
    'Missing historical interpretation',
    'Missing swim section interpretation',
    'Missing primary section interpretation',
    'Output already exists', 'Missing ANTHROPIC_API_KEY'];
  const detail = error instanceof Error && safeMessages.includes(error.message) ? error.message : 'details withheld';
  const status = error && typeof error === 'object' && 'status' in error && typeof error.status === 'number' ? error.status : null;
  console.error(JSON.stringify({ event: 'private_replay_failed', detail, http_status: status }));
  process.exitCode = 1;
});
