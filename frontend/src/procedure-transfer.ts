export type ProcedureTransfer = {
  version: 1; agent: string; description: string; steps: string[]; original_skill: string; base_hash: string;
};

const keys = ['agent', 'base_hash', 'description', 'original_skill', 'steps', 'version'];
export const MAX_PROCEDURE_FILE_BYTES = 32768;
export const procedureLine = (value: unknown, limit: number) => typeof value === 'string' && !!value.trim()
  && Array.from(value).length <= limit && !/[\p{C}\u2028\u2029]/u.test(value);

export function parseProcedureTransfer(text: string): ProcedureTransfer {
  if (new TextEncoder().encode(text).length > MAX_PROCEDURE_FILE_BYTES) throw new Error('file too large');
  const data: unknown = JSON.parse(text);
  if (!data || typeof data !== 'object' || Array.isArray(data)
      || JSON.stringify(Object.keys(data).sort()) !== JSON.stringify(keys)) throw new Error('invalid fields');
  const file = data as Record<string, unknown>;
  if (file.version !== 1 || typeof file.agent !== 'string' || !/^[a-z][a-z0-9_-]{0,63}$/.test(file.agent)
      || !procedureLine(file.description, 300) || !procedureLine(file.original_skill, 128)
      || typeof file.base_hash !== 'string' || !/^[a-f0-9]{64}$/.test(file.base_hash)
      || !Array.isArray(file.steps) || file.steps.length < 1 || file.steps.length > 20
      || !file.steps.every(step => procedureLine(step, 300))) throw new Error('invalid procedure');
  return file as ProcedureTransfer;
}

export function procedureTransferText(file: ProcedureTransfer): string {
  return JSON.stringify(parseProcedureTransfer(JSON.stringify(file)), null, 2) + '\n';
}
