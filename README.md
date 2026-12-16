# Stoic Ephor

Response-compression plugin and extension for Claude Code, Codex, and OMP (oh-my-pi). It trims AI prose across four configurable tiers while keeping grammar intact (according to tier rules) and leaving code blocks, error messages, file paths, and commands untouched.

You asked for a three-line fix and your coding assistant delivered a seven-paragraph greeting card opening with *"Sure, I'd be happy to help!"* and closing with *"Don't hesitate to reach out!"* Enough polite padding—let's get to the *tachles*. Unlike [Caveman](https://github.com/JuliusBrussee/caveman), which takes a club to your grammar to save tokens, Stoic Ephor prefers a scalpel and good posture: complete sentences in its lighter tiers, omitting articles or connecting prose only when the chosen tier permits it without ambiguity.

*(Yes, there is a certain irony in explaining a brevity plugin in a full README. Consider this the last time anyone here clears their throat.)*

## Prerequisites

Before you run the installer with the *chutzpah* of someone who skips requirements lists, make sure you have:

- **Node.js >= 18** (required by the installer, lifecycle hooks, and test suite)
- **Bash** (required by `install.sh` and `src/hooks/ephor-statusline.sh`)

## Supported Hosts

| Host | Integration | Installation |
| --- | --- | --- |
| **Claude Code** | Plugin manifest (`.claude-plugin/`), lifecycle hooks (`hooks/hooks.json`), status line helper (`src/hooks/ephor-statusline.sh`) | `bash install.sh` or `node bin/install.js` |
| **Codex** | Plugin manifest (`.codex-plugin/plugin.json`), lifecycle hooks (`hooks/hooks.json`, resolves `PLUGIN_ROOT` / `PLUGIN_DATA`) | Load as a Codex plugin pointing to the cloned repository |
| **OMP (oh-my-pi)** | Native extension (`src/omp/index.mjs`, declared in `package.json#omp.extensions`) | `omp plugin link /path/to/stoic-ephor` |

The repository also includes `commands/ephor.toml` (a custom slash-command template using `{{args}}` syntax)—sitting quietly in the hallway like a packed suitcase for a Gemini CLI integration nobody has wired hooks or an installer for yet.

## Install

### Claude Code

```bash
git clone https://github.com/meyrevived/stoic-ephor.git
cd stoic-ephor
bash install.sh
```

`install.sh` verifies Node.js >= 18 and delegates to `bin/install.js`, which:

1. Registers the cloned repository path in `$CLAUDE_CONFIG_DIR/settings.json` (defaults to `~/.claude/settings.json`) under `plugins`.
2. Configures `statusLine` to run `src/hooks/ephor-statusline.sh` if no `statusLine` is already set. Existing `statusLine` configurations are left alone—this installer is a *mensch*, not a houseguest who rearranges your kitchen.

Installer flags (`bash install.sh [flags]` or `node bin/install.js [flags]`):

| Flag | Description |
| --- | --- |
| `--dry-run` | Print planned changes without modifying `settings.json` |
| `--uninstall`, `-u` | Remove the plugin entry, `ephor-statusline` setting, and `.ephor-state` |
| `--help`, `-h` | Display usage information |

### OMP (oh-my-pi)

OMP does not execute Claude Code's `hooks/hooks.json`, so the bundled extension (`src/omp/index.mjs`) maps the same lifecycle directly onto OMP extension events. Every model, model role, and task subagent in the session inherits the active tier—no one slips out the back door to write an essay:

```bash
omp plugin link /path/to/stoic-ephor
```

The OMP extension:

- Injects the active tier block (`<!-- stoic-ephor:start -->` ... `<!-- stoic-ephor:end -->`) into the system prompt on every `before_agent_start` event (replaces any prior block and survives compaction).
- Registers the `/ephor [tier|off|stop|disable]` command.
- Reads the same configuration chain (`EPHOR_DEFAULT_TIER`, `.ephor/config.json`, `.ephor.json`, user config).
- Displays `[EPHOR]` (default tier) or `[EPHOR:<TIER>]` in the OMP status bar.
- Checks assistant replies every 10 turns for opening preambles and closing postambles and injects a one-turn correction when drift is detected.
- Exposes the skill via `skills/ephor/SKILL.md`.

State is shared with Claude Code via `$CLAUDE_CONFIG_DIR/.ephor-state` (defaults to `~/.claude/.ephor-state`), so you don't have to *schlep* your tier setting back and forth between hosts.

## Usage

### Slash Commands

```text
/ephor              # Activate at the default ephor tier
/ephor counsel      # Switch to counsel tier
/ephor ephor        # Switch to ephor tier
/ephor spartan      # Switch to spartan tier
/ephor leonidas     # Switch to leonidas tier
/ephor off          # Deactivate (aliases: /ephor stop, /ephor disable)
```

In Claude Code, fully-qualified `/stoic-ephor:ephor [tier]` commands are also recognized.

Explicit `/ephor` commands update both the active session state (`.ephor-state`) and the persisted user default (`defaultTier` in user config). Say it with a slash, and the Ephor remembers it next time.

### Natural-Language Triggers

- **Activate (at resolved default tier):** phrases matching `(activate|enable|turn on|start) ... ephor`, `ephor ... (mode|activate|enable|turn on|start)`, or `stoic mode`. Has no effect if the resolved default tier is `off` (you cannot summon what you have explicitly dismissed).
- **Deactivate:** phrases matching `(stop|disable|deactivate|turn off) ... ephor`, `ephor ... (stop|disable|deactivate|turn off)`, or `normal mode`.

Natural-language triggers change only the current session's `.ephor-state` file without overwriting your persisted `defaultTier` in `config.json`.

## Tiers

Four flavors of restraint, ranging from "philosopher at a salon" to "king shouting from a narrow pass":

| Tier | Style | Target Savings |
| --- | --- | --- |
| `counsel` | Complete sentences, aphorisms/metaphors permitted, philosophical framing | 20–35% |
| `ephor` | Imperative-dominant, short declaratives, articles dropped when unambiguous (default) | 40–55% |
| `spartan` | Single-clause sentences, no conjunctions or articles, headers/bullets over prose | 55–70% |
| `leonidas` | ALL CAPS `spartan` clipping loosened slightly for bombastic, historically accurate 5th-century BCE Spartan drama (code blocks unchanged) | 45–65% |

Target savings are design goals, not blood oaths; actual token reduction depends on prompt type, model, and code-to-prose ratio.

> **Historical disclaimer (for the classicists already reaching for their red pens):** Spartan Ephors were 5th-century BCE magistrates, and Leonidas I fell at Thermopylae in 480 BCE—roughly 180 years before Zeno of Citium founded Stoicism in Athens (~300 BCE). The `leonidas` tier respects the calendar: pure 5th-century BCE Lakedaimonian war-drama at battle volume, zero Stoic anachronisms.

### Examples

**Prompt:** "Why does this Go interface feel wrong?"

**Baseline (uncompressed—reading like Cousin Shlomo padding a term paper to hit the word count):**
> Sure, I'd be happy to help! The issue you're running into is actually a pretty common one in Go. Your interface is likely too large, which is sometimes called a "fat interface" antipattern. Basically, when you define an interface with many methods, you're forcing every implementor to provide all of them, even when they only need a subset. This goes against Go's philosophy of small, composable interfaces. You might want to consider breaking it up into smaller, more focused interfaces that can be composed together. This is often referred to as the Interface Segregation Principle. Let me know if you'd like me to show you how to refactor it!

**`counsel`:**
> The interface demands too much of its implementors — a form of coupling disguised as abstraction. In Go, the smallest interface that captures a behavior is the correct one. An interface with seven methods is seven promises every implementor must keep, whether relevant or not. Split by capability: a `Reader` reads, a `Closer` closes, a `ReadCloser` composes both. The obstacle reveals the path — your large interface, broken apart, becomes the composable design Go rewards.

**`ephor`:**
> Interface is too large. Every method is a promise every implementor must keep. Split by capability — `Reader` reads, `Closer` closes. Compose with embedding.

**`spartan`:**
> Interface too large. Split by capability. Compose with embedding.

**`leonidas`:**
> INTERFACE TOO FAT FOR THE PASS. SPLIT BY CAPABILITY. COMPOSE WITH EMBEDDING.

## How It Works

For Claude Code and Codex, `hooks/hooks.json` registers three lifecycle hooks (each capped at a 5-second timeout—no hook gets to linger over coffee):

| Event | Script | Behavior |
| --- | --- | --- |
| `SessionStart` (`startup\|resume\|clear\|compact`) | `src/hooks/ephor-activate.js` | Resolves the default tier, writes `.ephor-state` (or removes it if `off`), and emits `skills/ephor/SKILL.md` + `src/tiers/<tier>.md`. |
| `UserPromptSubmit` | `src/hooks/ephor-mode-tracker.js` | Parses `/ephor` commands and natural-language triggers, updates `.ephor-state` (and user config on explicit commands), injects per-turn reinforcement, and appends any pending drift correction. |
| `Stop` | `src/hooks/ephor-response-check.js` | Increments `.ephor-check-count` and, every 10th response while active, checks the first line for opening pleasantries and the last three lines for closing offers. Violations are recorded in `.ephor-drift` for the next turn. |

Both `SessionStart` and `UserPromptSubmit` configure `additionalContextLimit: 2500` in `hooks/hooks.json`.

Think of the `Stop` hook as a polite *nudnik* with a clipboard. Every ten turns it audits the first line for *"Great question!"* and the last three lines for *"Hope this helps!"*—and if the model has relapsed into customer-service *narishkeit*, the next turn delivers a quiet corrective tap on the shoulder.

## Context Window Impact

Yes, telling an LLM to talk less does cost a few tokens upfront—like paying a toll to get off a congested highway. Measured from the current `skills/ephor/SKILL.md` body, `src/tiers/*.md`, and `src/hooks/ephor-mode-tracker.js`:

| Component | Words | Size | Frequency |
| --- | --- | --- | --- |
| `SessionStart` (`SKILL.md` body + `ephor` tier, default) | 697 | ~4.7 KB | Once per session / compaction |
| `SessionStart` (`SKILL.md` body + `leonidas` tier, largest) | 919 | ~6.2 KB | Once per session / compaction |
| `UserPromptSubmit` per-turn reinforcement | 25–40 | 227–351 B | Every user prompt while active |

Using a ~0.75 words/token approximation for mixed prose and Markdown, `SessionStart` adds roughly 900–1,250 tokens once per session (~0.5–0.6% of a 200K-token window), and per-turn reinforcement adds roughly 35–55 tokens (~0.02–0.03%). On a turn that switches tiers, `UserPromptSubmit` injects the full target tier file (`src/tiers/<tier>.md`) instead of the short per-turn summary.

## Configuration

### Tier Resolution Order

Highest priority first (because somebody has to win the argument):

1. **Environment variable:** `EPHOR_DEFAULT_TIER` (`off`, `counsel`, `ephor`, `spartan`, or `leonidas`; case-insensitive).
2. **Repo-local config:** walks up from the current working directory (up to 64 parent directories, ignoring symlinks), checking `.ephor/config.json` before `.ephor.json` in each directory:
   ```json
   { "defaultTier": "spartan" }
   ```
3. **User config:** auto-updated by `/ephor <tier>` and `/ephor off`:
   - `$XDG_CONFIG_HOME/stoic-ephor/config.json` if `XDG_CONFIG_HOME` is set
   - `%APPDATA%\stoic-ephor\config.json` on Windows
   - `~/.config/stoic-ephor/config.json` otherwise
4. **Built-in default:** `ephor`

### Environment Variables

| Variable | Default | Purpose |
| --- | --- | --- |
| `EPHOR_DEFAULT_TIER` | *(unset)* | Overrides repo and user config default tier (`off`, `counsel`, `ephor`, `spartan`, `leonidas`). |
| `CLAUDE_CONFIG_DIR` | `~/.claude` | Directory holding Claude Code's `settings.json`, `.ephor-state`, `.ephor-drift`, and `.ephor-check-count`. |
| `XDG_CONFIG_HOME` | `~/.config` | Base directory for user config (`$XDG_CONFIG_HOME/stoic-ephor/config.json`). |
| `PLUGIN_ROOT` / `PLUGIN_DATA` | *(host-provided)* | Used by `hooks/hooks.json` in Codex environments in place of `CLAUDE_PLUGIN_ROOT` / `CLAUDE_CONFIG_DIR`. |

## Statusline (Claude Code)

When no `statusLine` is configured in `settings.json`, the installer registers `src/hooks/ephor-statusline.sh`. The script reads `$CLAUDE_CONFIG_DIR/.ephor-state`—refusing symlinks, capping reads at 64 bytes, and whitelisting the tier name like my nephew Doron from Israel: locked down, fast on its feet, and impossible to rattle, even when all it's guarding is a single word. It prints a gray ANSI badge matching OMP's format (`[EPHOR]`, `[EPHOR:COUNSEL]`, `[EPHOR:SPARTAN]`, or `[EPHOR:LEONIDAS]`), and when Ephor is off (`.ephor-state` removed or set to `off`), it prints *gornisht*.

If a `statusLine` is already configured, the installer leaves it untouched.

### Adding to an Existing Status Line

Call `ephor-statusline.sh` from your existing status line script (the example below uses `jq` to parse Claude Code's status line JSON input):

```bash
#!/usr/bin/env bash
input=$(cat)

MODEL=$(echo "$input" | jq -r '.model.display_name')
EPHOR=$(bash /path/to/stoic-ephor/src/hooks/ephor-statusline.sh)

echo "[$MODEL] $EPHOR"
```

### Manual Setup

Add the following to `~/.claude/settings.json` (or `$CLAUDE_CONFIG_DIR/settings.json`):

```json
{
  "statusLine": {
    "type": "command",
    "command": "bash /path/to/stoic-ephor/src/hooks/ephor-statusline.sh"
  }
}
```

## Development & Testing

Be a *mensch* and run the test suite before opening a PR. It uses Node's built-in test runner (`Node.js >= 18`, zero external dependencies—a genuine minor miracle in the JavaScript ecosystem):

```bash
npm test
```

### Benchmarks

Want proof that fewer adjectives actually mean fewer tokens? `benchmarks/run.sh` and `benchmarks/run-all.sh` compare output token counts against Vertex AI Claude endpoints using the 12 prompts in `benchmarks/prompts.json` (10 conversational, 2 document). They require an authenticated `gcloud` CLI, `ANTHROPIC_VERTEX_PROJECT_ID`, `curl`, `jq`, and optionally `bc`:

```bash
# Single tier or all tiers (default model in script: claude-haiku-4-5; override via EPHOR_BENCH_MODEL)
ANTHROPIC_VERTEX_PROJECT_ID=my-project bash benchmarks/run.sh [counsel|ephor|spartan|leonidas|all]

# Full matrix: 4 cycles x 3 models (Opus, Sonnet, Haiku) x 4 tiers (48 sequential runs—make tea)
ANTHROPIC_VERTEX_PROJECT_ID=my-project bash benchmarks/run-all.sh
```

## Uninstall

Had enough discipline and miss being told every question is a great question? Remove the Claude Code plugin entry, `ephor-statusline` `statusLine` entry, and `.ephor-state`:

```bash
node bin/install.js --uninstall
```

User configuration in `~/.config/stoic-ephor/config.json` (or `$XDG_CONFIG_HOME/stoic-ephor/config.json`) is left intact in case you ever come back to your senses.

## Guiding Principles

Three rules in `skills/ephor/SKILL.md` frame the persona—modern labels for ideas Epictetus and Marcus Aurelius already worked out two millennia ago without a single slide deck:

1. **Dichotomy of Control.** Treat legacy code and prior design flaws as external facts; act only on what can be changed. (Yelling at a 2019 migration script does not move the sprint.)
2. **Objective Representation.** Describe defects mechanically rather than emotionally.
3. **The Obstacle is the Way.** Use technical constraints to narrow the solution space rather than working around them.

## License

MIT
