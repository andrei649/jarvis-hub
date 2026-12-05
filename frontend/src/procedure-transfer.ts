export type ProcedureRuntimeDependencies = {
  required_tools: string[];
  mcp_servers: string[];
};

export type ProcedureTransfer = {
  version: 1;
  agent: string;
  description: string;
  steps: string[];
  original_skill: string;
  base_hash: string;
  prior_hashes?: string[];
  source_files?: string[];
  runtime_dependencies?: ProcedureRuntimeDependencies;
};

const requiredKeys = ['agent', 'base_hash', 'description', 'original_skill', 'steps', 'version'];
const allowedKeys = new Set([...requiredKeys, 'prior_hashes', 'runtime_dependencies', 'source_files']);
const HASH_RE = /^[a-f0-9]{64}$/;
const TOKEN_RE = /^[A-Za-z0-9_-]{1,128}$/;
export const MAX_PROCEDURE_FILE_BYTES = 32768;
export const procedureLine = (value: unknown, limit: number) => typeof value === 'string' && !!value.trim()
  && Array.from(value).length <= limit && !/[\p{C}\u2028\u2029]/u.test(value);

function validRuntimeDeps(value: unknown): value is ProcedureRuntimeDependencies {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return false;
  const keys = Object.keys(value).sort();
  if (JSON.stringify(keys) !== JSON.stringify(['mcp_servers', 'required_tools'])) return false;
  const deps = value as Record<string, unknown>;
  return Array.isArray(deps.required_tools) && deps.required_tools.length <= 20
    && deps.required_tools.every(item => typeof item === 'string' && TOKEN_RE.test(item))
    && Array.isArray(deps.mcp_servers) && deps.mcp_servers.length <= 20
    && deps.mcp_servers.every(item => typeof item === 'string' && /^[A-Za-z0-9_-]{1,64}$/.test(item));
}

export function parseProcedureTransfer(text: string): ProcedureTransfer {
  if (new TextEncoder().encode(text).length > MAX_PROCEDURE_FILE_BYTES) throw new Error('file too large');
  const data: unknown = JSON.parse(text);
  if (!data || typeof data !== 'object' || Array.isArray(data)) throw new Error('invalid fields');
  const presentKeys = Object.keys(data);
  if (!requiredKeys.every(k => Object.prototype.hasOwnProperty.call(data, k))
      || !presentKeys.every(k => allowedKeys.has(k))) throw new Error('invalid fields');
  const file = data as Record<string, unknown>;
  if (file.version !== 1 || typeof file.agent !== 'string' || !/^[a-z][a-z0-9_-]{0,63}$/.test(file.agent)
      || !procedureLine(file.description, 300) || !procedureLine(file.original_skill, 128)
      || typeof file.base_hash !== 'string' || !HASH_RE.test(file.base_hash)
      || !Array.isArray(file.steps) || file.steps.length < 1 || file.steps.length > 20
      || !file.steps.every(step => procedureLine(step, 300))) throw new Error('invalid procedure');
  if (file.prior_hashes !== undefined
      && (!Array.isArray(file.prior_hashes) || file.prior_hashes.length > 20
          || !file.prior_hashes.every(hash => typeof hash === 'string' && HASH_RE.test(hash)))) {
    throw new Error('invalid procedure');
  }
  if (file.source_files !== undefined
      && (!Array.isArray(file.source_files) || file.source_files.length > 20
          || !file.source_files.every(src => procedureLine(src, 128) && !src.includes('..') && !src.includes('://')))) {
    throw new Error('invalid procedure');
  }
  if (file.runtime_dependencies !== undefined && !validRuntimeDeps(file.runtime_dependencies)) {
    throw new Error('invalid procedure');
  }
  return file as ProcedureTransfer;
}

export function procedureTransferText(file: ProcedureTransfer): string {
  return JSON.stringify(parseProcedureTransfer(JSON.stringify(file)), null, 2) + '\n';
}
