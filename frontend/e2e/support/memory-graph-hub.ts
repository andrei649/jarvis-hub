/* Starts, stops and restarts the memory map lane's hub (memory_graph_hub.py) on one home. */
import { spawn, type ChildProcess } from 'node:child_process';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const python = process.env.E2E_PYTHON || (process.platform === 'win32' ? '.venv\\Scripts\\python.exe' : '.venv/bin/python');

export class MemoryGraphHub {
  private child: ChildProcess | null = null;
  private log = '';
  private readonly home = mkdtempSync(join(tmpdir(), 'nerva-memory-graph-'));
  constructor(private readonly port: number) {}

  async start(): Promise<void> {
    const child = spawn(python, ['frontend/e2e/support/memory_graph_hub.py', String(this.port), this.home],
      { cwd: resolve(dirname(fileURLToPath(import.meta.url)), '../../..'), stdio: ['ignore', 'pipe', 'pipe'] });
    this.child = child;
    const keep = (chunk: Buffer) => { this.log = (this.log + chunk.toString('utf-8')).slice(-8000); };
    child.stdout.on('data', keep); child.stderr.on('data', keep);
    const until = Date.now() + 120_000;
    while (Date.now() < until) {
      if (child.exitCode !== null) break;
      const ready = await fetch(`http://127.0.0.1:${this.port}/readyz`).then(r => r.ok, () => false);
      if (ready) return;
      await new Promise(r => setTimeout(r, 300));
    }
    await this.stop();
    throw new Error('the memory map hub did not start:\n' + this.log);
  }

  async stop(): Promise<void> {
    const child = this.child;
    this.child = null;
    if (!child || child.exitCode !== null) return;
    const gone = new Promise<void>(r => child.once('exit', () => r()));
    child.kill('SIGTERM');
    const timer = setTimeout(() => child.kill('SIGKILL'), 20_000);
    await gone;
    clearTimeout(timer);
  }

  async restart(): Promise<void> { await this.stop(); await this.start(); }
  async discard(): Promise<void> { await this.stop(); rmSync(this.home, { recursive: true, force: true }); }
}
