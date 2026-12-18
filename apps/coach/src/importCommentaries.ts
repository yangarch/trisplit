/** Load reviewed comparison text into the owner's dashboard without creating jobs or deliveries. */
import fs from 'node:fs';
import { CoachStore } from './store';

const [database, owner, manifest, mode] = process.argv.slice(2);
if (mode !== undefined && mode !== '--replace') throw new Error('Invalid import option');
const ownerId = Number(owner);
if (!database || !fs.statSync(database).isFile() || !Number.isSafeInteger(ownerId) || ownerId <= 0 || !manifest) {
  throw new Error('Usage: importCommentaries EXISTING_DB OWNER_ID PRIVATE_MANIFEST_JSON [--replace]');
}
const entries: unknown = JSON.parse(fs.readFileSync(manifest, 'utf8'));
if (!Array.isArray(entries) || !entries.length || entries.some(row =>
  !row || !Number.isSafeInteger(row.activity_id) || row.activity_id <= 0
  || typeof row.model !== 'string' || typeof row.provider !== 'string' || typeof row.text !== 'string')) {
  throw new Error('Invalid commentary manifest');
}
const store = new CoachStore(database, ownerId, { recover: false });
try {
  const imported = store.db.transaction(() => {
    let count = 0;
    for (const row of entries) {
      if (!store.workoutAnalyses({id: row.activity_id, limit: 1}).length) throw new Error('Workout not found for owner');
      if (store.saveCommentary(row.activity_id, row.provider, row.model, row.text, mode === '--replace')) count++;
    }
    return count;
  })();
  console.log(JSON.stringify({imported, existing: entries.length - imported}));
} finally { store.close(); }
