const { describe, it, beforeEach, afterEach } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('fs');
const path = require('path');
const os = require('os');
const { pathToFileURL } = require('node:url');

const extensionPath = path.join(__dirname, '..', 'src', 'omp', 'index.mjs');
let extensionPromise;

function makePi() {
  const handlers = new Map();
  const commands = new Map();
  return {
    handlers,
    commands,
    on(event, handler) {
      const list = handlers.get(event) ?? [];
      list.push(handler);
      handlers.set(event, list);
    },
    registerCommand(name, definition) {
      commands.set(name, definition);
    },
  };
}

function makeCtx(cwd) {
  return {
    cwd,
    ui: { statuses: [], notifies: [], setStatus(key, value) { this.statuses.push([key, value]); }, notify() {} },
  };
}

async function fire(pi, event, payload, ctx) {
  for (const handler of pi.handlers.get(event) ?? []) {
    const result = await handler(payload, ctx);
    if (result !== undefined) return result;
  }
  return undefined;
}

describe('omp extension', () => {
  let tmpDir;

  beforeEach(() => {
    tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'ephor-omp-'));
    process.env.CLAUDE_CONFIG_DIR = tmpDir;
    process.env.XDG_CONFIG_HOME = path.join(tmpDir, 'xdg-config');
    delete process.env.EPHOR_DEFAULT_TIER;
    extensionPromise = import(pathToFileURL(extensionPath).href);
  });

  afterEach(() => {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  });

  it('parses explicit and natural-language tier changes', async () => {
    const { parseTierCommand, parseTierIntent } = await extensionPromise;
    assert.equal(parseTierCommand('/ephor spartan'), 'spartan');
    assert.equal(parseTierCommand('/ephor'), 'ephor');
    assert.equal(parseTierCommand('/ephor bogus'), null);
    assert.equal(parseTierCommand('/ephoral'), null);
    assert.equal(parseTierIntent('normal mode'), 'off');
    assert.equal(parseTierIntent('activate ephor'), 'ephor');
    assert.equal(parseTierIntent('explain this code'), null);
  });

  it('injects the active tier into the system prompt', async () => {
    const ext = (await extensionPromise).default;
    const pi = makePi();
    ext(pi);
    const ctx = makeCtx(tmpDir);

    await fire(pi, 'session_start', {}, ctx);
    assert.equal(fs.readFileSync(path.join(tmpDir, '.ephor-state'), 'utf8'), 'ephor');

    const result = await fire(
      pi,
      'before_agent_start',
      { reason: 'prompt', prompt: 'explain this code', systemPrompt: ['BASE'] },
      ctx,
    );
    assert.ok(Array.isArray(result.systemPrompt));
    assert.equal(result.systemPrompt[0], 'BASE');
    assert.match(result.systemPrompt.at(-1), /STOIC EPHOR ACTIVE — tier: ephor/);
    assert.match(result.systemPrompt.at(-1), /Dichotomy of Control/);
    assert.match(result.systemPrompt.at(-1), /Imperative sentences/);
  });

  it('does not duplicate the block when the base already contains it', async () => {
    const ext = (await extensionPromise).default;
    const pi = makePi();
    ext(pi);
    const ctx = makeCtx(tmpDir);

    const first = await fire(
      pi,
      'before_agent_start',
      { reason: 'prompt', prompt: 'hello', systemPrompt: ['BASE'] },
      ctx,
    );
    const second = await fire(
      pi,
      'before_agent_start',
      { reason: 'prompt', prompt: 'again', systemPrompt: first.systemPrompt },
      ctx,
    );
    const joins = second.systemPrompt.filter((part) => part.includes('STOIC EPHOR ACTIVE'));
    assert.equal(joins.length, 1);
  });

  it('switches tier through the /ephor command and persists it', async () => {
    const ext = (await extensionPromise).default;
    const pi = makePi();
    ext(pi);
    const ctx = makeCtx(tmpDir);

    await pi.commands.get('ephor').handler('spartan', ctx);
    assert.equal(fs.readFileSync(path.join(tmpDir, '.ephor-state'), 'utf8'), 'spartan');
    const config = JSON.parse(
      fs.readFileSync(path.join(tmpDir, 'xdg-config', 'stoic-ephor', 'config.json'), 'utf8'),
    );
    assert.equal(config.defaultTier, 'spartan');

    await pi.commands.get('ephor').handler('off', ctx);
    assert.equal(fs.existsSync(path.join(tmpDir, '.ephor-state')), false);
    assert.equal(ctx.ui.statuses.at(-1)[1], undefined);
  });

  it('stops injecting when turned off', async () => {
    const ext = (await extensionPromise).default;
    const pi = makePi();
    ext(pi);
    const ctx = makeCtx(tmpDir);

    await fire(pi, 'session_start', {}, ctx);
    await fire(
      pi,
      'before_agent_start',
      { reason: 'prompt', prompt: 'stop ephor', systemPrompt: ['BASE'] },
      ctx,
    );
    const result = await fire(
      pi,
      'before_agent_start',
      { reason: 'prompt', prompt: 'next', systemPrompt: ['BASE'] },
      ctx,
    );
    assert.equal(result, undefined);
    assert.equal(fs.existsSync(path.join(tmpDir, '.ephor-state')), false);
  });

  it('adds a drift correction after ten responses', async () => {
    const ext = (await extensionPromise).default;
    const pi = makePi();
    ext(pi);
    const ctx = makeCtx(tmpDir);
    await fire(pi, 'session_start', {}, ctx);

    for (let i = 0; i < 10; i += 1) {
      await fire(pi, 'assistant_message', {
        message: { content: [{ type: 'text', text: "Sure, I'd be happy to help. Let me know if you need more." }] },
      }, ctx);
    }

    const result = await fire(
      pi,
      'before_agent_start',
      { reason: 'prompt', prompt: 'next', systemPrompt: ['BASE'] },
      ctx,
    );
    assert.match(result.systemPrompt.at(-1), /CORRECTION/);
    assert.match(result.systemPrompt.at(-1), /opening pleasantries/);
    assert.match(result.systemPrompt.at(-1), /closing offers/);
  });
});
