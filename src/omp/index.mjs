/**
 * Stoic Ephor extension for OMP (oh-my-pi).
 *
 * OMP sessions do not read Claude Code's `hooks/hooks.json`. This module ports
 * the same behavior onto OMP's extension events so every session, every model
 * role, and every task subagent receives the active tier:
 *
 *   - `session_start`        resolves and records the tier (SessionStart hook)
 *   - `before_agent_start`   parses tier commands and injects the tier block
 *                            into the system prompt (UserPromptSubmit hook)
 *   - `assistant_message`    records preamble/postamble drift every 10 replies
 *   - `/ephor`               switches tier, persists it, updates the status line
 */

import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";

const require = createRequire(import.meta.url);
const {
  VALID_TIERS,
  getConfigDir,
  findRepoConfigPath,
  saveDefaultTier,
  safeWriteFlag,
} = require("../hooks/ephor-config.js");

const PLUGIN_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "..");
const SKILL_PATH = path.join(PLUGIN_ROOT, "skills", "ephor", "SKILL.md");
const TIERS_DIR = path.join(PLUGIN_ROOT, "src", "tiers");
const stateDir = () =>
  process.env.CLAUDE_CONFIG_DIR || path.join(os.homedir(), ".claude");
const flagPath = () => path.join(stateDir(), ".ephor-state");

const BLOCK_START = "<!-- stoic-ephor:start -->";
const BLOCK_END = "<!-- stoic-ephor:end -->";
const CHECK_INTERVAL = 10;

const TIER_RULES = {
  counsel:
    "Complete sentences. Aphorisms/metaphors permitted when they compress meaning. " +
    "Philosophical framing on setbacks. No hedging.",
  ephor:
    "Imperative sentences. Drop filler/hedging/articles when unambiguous. " +
    "One idea per sentence. Code alone when code suffices.",
  spartan:
    "Single-clause sentences only. No conjunctions. No articles. " +
    "Headers over paragraphs. No prose around code unless genuinely ambiguous.",
  leonidas:
    "ALL CAPS prose. Code blocks unchanged. " +
    "Complete sentences. Aphorisms/metaphors permitted. Philosophical framing.",
};

const PREAMBLES = [
  /^sure[,!.\s]/i,
  /^of course[,!.\s]/i,
  /^absolutely[,!.\s]/i,
  /^great question[,!.\s]/i,
  /^i'?d be happy to/i,
  /^let me help/i,
  /^i can help/i,
  /^that'?s a great/i,
];

const POSTAMBLES = [
  /let me know if (?:you )?(?:have|need|want)/i,
  /hope this helps/i,
  /feel free to (?:ask|reach|let)/i,
  /(?:i'?m )?happy to help (?:further|more)/i,
  /don'?t hesitate to/i,
];

const skillBody = readBody(SKILL_PATH).replace(/^---[\s\S]*?---\s*/, "").trim();
const tierBodies = new Map();

function readBody(filePath) {
  try {
    return fs.readFileSync(filePath, "utf8");
  } catch {
    return "";
  }
}

function tierBody(tier) {
  if (!tierBodies.has(tier)) {
    const body = readBody(path.join(TIERS_DIR, `${tier}.md`)).trim();
    tierBodies.set(tier, body || TIER_RULES[tier] || "");
  }
  return tierBodies.get(tier);
}

function readTierFromConfigFile(configPath) {
  try {
    const config = JSON.parse(fs.readFileSync(configPath, "utf8"));
    const tier = String(config?.defaultTier ?? "").toLowerCase();
    if (VALID_TIERS.includes(tier)) return tier;
  } catch {
    /* missing or invalid */
  }
  return null;
}

/** Resolve the configured default tier, walking up from `cwd` for repo config. */
export function resolveDefaultTier(cwd = process.cwd()) {
  const envTier = String(process.env.EPHOR_DEFAULT_TIER ?? "").toLowerCase();
  if (VALID_TIERS.includes(envTier)) return envTier;

  const repoConfigPath = findRepoConfigPath(cwd);
  if (repoConfigPath) {
    const repoTier = readTierFromConfigFile(repoConfigPath);
    if (repoTier) return repoTier;
  }

  const userTier = readTierFromConfigFile(path.join(getConfigDir(), "config.json"));
  if (userTier) return userTier;

  return "ephor";
}

/**
 * Parse an explicit `/ephor [tier]` command. Returns the requested tier,
 * `"ephor"` for a bare command, or `null` when the prompt is not a command
 * or names an invalid tier.
 */
export function parseTierCommand(prompt) {
  const match = /^\s*\/(?:stoic-ephor:)?ephor(?![\w-])(?:\s+(\S+))?/i.exec(String(prompt ?? ""));
  if (!match) return null;
  const arg = String(match[1] ?? "").toLowerCase();
  if (!arg) return "ephor";
  if (arg === "stop" || arg === "disable") return "off";
  return VALID_TIERS.includes(arg) ? arg : null;
}

/** Resolve natural-language activation/deactivation. */
export function parseTierIntent(prompt, cwd = process.cwd()) {
  const text = String(prompt ?? "").toLowerCase();
  const command = parseTierCommand(prompt);
  if (command !== null) return command;

  const deactivate =
    /\b(stop|disable|deactivate|turn off)\b[\s\S]*\bephor\b/.test(text) ||
    /\bephor\b[\s\S]*\b(stop|disable|deactivate|turn off)\b/.test(text) ||
    /\bnormal mode\b/.test(text);
  if (deactivate) return "off";

  const activate =
    /\b(activate|enable|turn on|start)\b[\s\S]*\bephor\b/.test(text) ||
    /\bephor\b[\s\S]*\b(mode|activate|enable|turn on|start)\b/.test(text) ||
    /\bstoic mode\b/.test(text);
  if (activate) {
    const tier = resolveDefaultTier(cwd);
    return tier === "off" ? null : tier;
  }

  return null;
}

function stripBlock(text) {
  return text.replace(
    new RegExp(`\\n*${BLOCK_START}[\\s\\S]*?${BLOCK_END}\\n*`, "g"),
    "\n",
  );
}

function appendBlock(base, block) {
  if (Array.isArray(base)) {
    return [...base.map((part) => (typeof part === "string" ? stripBlock(part) : part)), block];
  }
  if (typeof base === "string") return `${stripBlock(base)}\n\n${block}`;
  return block;
}

function statusLabel(tier) {
  if (tier === "off") return undefined;
  return tier === "ephor" ? "[EPHOR]" : `[EPHOR:${tier.toUpperCase()}]`;
}

export default function stoicEphor(pi) {
  let tier = resolveDefaultTier(process.cwd());
  let checks = 0;
  const drift = new Set();

  const active = () => tier !== "off";

  function buildBlock() {
    if (!active()) {
      drift.clear();
      return "";
    }

    const parts = [`STOIC EPHOR ACTIVE — tier: ${tier}`];
    if (skillBody) parts.push(skillBody);
    const body = tierBody(tier);
    if (body) parts.push(body);

    if (drift.size > 0) {
      const violations = [...drift];
      drift.clear();
      const named = violations
        .map((v) =>
          v === "preamble"
            ? "opening pleasantries"
            : v === "postamble"
              ? "closing offers"
              : v,
        )
        .join(" and ");
      parts.push(
        `CORRECTION: Your last response included ${named}. ` +
          "The Ephor does not greet, hedge, or offer. Correct immediately.",
      );
    }

    return `${BLOCK_START}\n${parts.join("\n\n")}\n${BLOCK_END}`;
  }

  function setStatus(ctx) {
    try {
      ctx.ui.setStatus("ephor", statusLabel(tier));
    } catch {
      /* non-interactive mode */
    }
  }

  function applyTier(next, persistDefault, ctx) {
    tier = next;
    if (next === "off") {
      try {
        fs.unlinkSync(flagPath());
      } catch {
        /* may not exist */
      }
    } else {
      safeWriteFlag(flagPath(), next);
    }
    if (persistDefault) saveDefaultTier(next);
    setStatus(ctx);
  }

  pi.on("session_start", async (_event, ctx) => {
    tier = resolveDefaultTier(ctx.cwd);
    if (active()) safeWriteFlag(flagPath(), tier);
    else {
      try {
        fs.unlinkSync(flagPath());
      } catch {
        /* may not exist */
      }
    }
    setStatus(ctx);
  });

  pi.on("before_agent_start", async (event, ctx) => {
    if (event.reason === "revive") return;

    const command = parseTierCommand(event.prompt);
    const next = parseTierIntent(event.prompt, ctx.cwd);
    if (next !== null && (next !== tier || command !== null)) {
      applyTier(next, command !== null, ctx);
    }

    const block = buildBlock();
    if (!block) return;
    return { systemPrompt: appendBlock(event.systemPrompt, block) };
  });

  pi.on("assistant_message", (event) => {
    if (!active()) return;
    checks += 1;
    if (checks % CHECK_INTERVAL !== 0) return;

    const content = Array.isArray(event.message?.content) ? event.message.content : [];
    const text = content
      .filter((block) => block.type === "text")
      .map((block) => block.text)
      .join("\n");
    if (!text) return;

    const firstLine = text.split("\n")[0] ?? "";
    const lastLines = text.split("\n").slice(-3).join(" ");

    if (PREAMBLES.some((pattern) => pattern.test(firstLine))) drift.add("preamble");
    if (POSTAMBLES.some((pattern) => pattern.test(lastLines))) drift.add("postamble");
  });

  pi.registerCommand("ephor", {
    description: "Switch Stoic Ephor tier (counsel/ephor/spartan/leonidas) or turn it off",
    async handler(args, ctx) {
      const arg = String(args ?? "").trim().toLowerCase().split(/\s+/)[0];
      let next;

      if (!arg) next = "ephor";
      else if (arg === "off" || arg === "stop" || arg === "disable") next = "off";
      else if (VALID_TIERS.includes(arg)) next = arg;
      else {
        ctx.ui.notify(
          `Unknown Ephor tier "${arg}". Use counsel, ephor, spartan, or leonidas.`,
          "warning",
        );
        return;
      }

      applyTier(next, true, ctx);
      ctx.ui.notify(next === "off" ? "Stoic Ephor off." : `Stoic Ephor: ${next}.`, "info");
    },
  });
}
