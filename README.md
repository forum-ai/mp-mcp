# Materials Project for your AI assistant

[![Tests](https://img.shields.io/github/actions/workflow/status/forum-ai/mp-mcp/ci.yml?branch=main&label=tests)](https://github.com/forum-ai/mp-mcp/actions/workflows/ci.yml)
[![Coverage](https://img.shields.io/codecov/c/github/forum-ai/mp-mcp/main?label=coverage)](https://app.codecov.io/gh/forum-ai/mp-mcp)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
[![Deploy](https://img.shields.io/github/actions/workflow/status/forum-ai/mp-mcp/deploy.yml?branch=main&label=deploy)](https://github.com/forum-ai/mp-mcp/actions/workflows/deploy.yml)
[![Server](https://img.shields.io/website?url=https%3A%2F%2Fmp.forum-ai.org%2Fhealth&label=server&up_message=up&down_message=down)](https://mp.forum-ai.org/health)
[![Release](https://img.shields.io/github/v/release/forum-ai/mp-mcp?label=release)](https://github.com/forum-ai/mp-mcp/releases/latest)
[![Python](https://img.shields.io/python/required-version-toml?tomlFilePath=https%3A%2F%2Fraw.githubusercontent.com%2Fforum-ai%2Fmp-mcp%2Fmain%2Fpyproject.toml)](https://github.com/forum-ai/mp-mcp/blob/main/pyproject.toml)
[![License](https://img.shields.io/badge/license-BSD--3--Clause--LBNL-blue)](https://github.com/forum-ai/mp-mcp/blob/main/LICENSE)
[![MCP clients](https://img.shields.io/badge/MCP%20clients-Claude%20Code%20%C2%B7%20Codex%20%C2%B7%20Antigravity%20%C2%B7%20Gemini%20CLI%20%C2%B7%20VS%20Code%20%C2%B7%20Cursor-blue)](#connect-it)
[![Materials Project API](https://img.shields.io/badge/Materials%20Project-API-008080)](https://docs.materialsproject.org/downloading-data/using-the-api)

Connect an AI app to the [Materials Project](https://materialsproject.org) and ask about its data in plain language. The app can look up properties of known materials, find materials that meet your criteria, and fetch band structures, phonons, phase diagrams, and crystal structure files. Query results, structure files, and full pymatgen objects come as download links that last up to one hour. Each answer names the Materials Project ID of every material it used, so you can check it on the website.

**Which apps work.** Claude Code works today; it is Anthropic’s assistant that runs in a terminal window. Codex and Antigravity have steps below, and Gemini CLI, VS Code and Cursor have steps in [Installation on other platforms](OTHER_PLATFORMS.md). If one fails, please [open an issue](https://github.com/forum-ai/mp-mcp/issues). The chat in the Claude desktop app, claude.ai in a browser and ChatGPT can't be connected yet.

## Before you start: get your free API key

An API key is a personal code that lets an app use your Materials Project account.

1. Go to <https://next-gen.materialsproject.org/api> and log in. If you don't have an account yet, that page lets you create one for free.
2. Copy the key shown on that page, and keep the page open until you have pasted the key into your app.

Treat the key like a password and don't share it.

## Connect it

Find your app below and follow its steps in order. Each section also shows how to remove it again.

### Claude Code

**Add it**

1. **In a terminal**, start Claude Code:

   ```bash
   claude
   ```

2. **In Claude Code**, type these two commands, one at a time. The first adds the FORUM-AI plugin list (Claude Code calls it a marketplace); the second installs the Materials Project plugin from it.

   ```
   /plugin marketplace add forum-ai/mp-mcp
   ```

   ```
   /plugin install mp-mcp@forum-ai-mp-mcp
   ```

3. **In Claude Code**, a box asks for your API key. Paste it and press Enter. Claude Code stores it in your computer's password store.

**Remove it**

1. **In a terminal** (not inside Claude Code), run:

   ```bash
   claude plugin uninstall mp-mcp@forum-ai-mp-mcp
   ```

2. Optional: to remove the FORUM-AI plugin list as well, run this too:

   ```bash
   claude plugin marketplace remove forum-ai-mp-mcp
   ```

### Codex

**Add it**

1. Copy this block and replace `YOUR_MP_KEY` with your API key (keep the quote marks around it). Paste it in a terminal (macOS or Linux) and press Enter.

   ```bash
   curl -fsSL --create-dirs -o ~/.codex/mp-mcp.tar.gz https://github.com/forum-ai/mp-mcp/archive/refs/heads/main.tar.gz &&
   rm -rf ~/.codex/mp-mcp.new && mkdir -p ~/.codex/mp-mcp.new &&
   tar -xzf ~/.codex/mp-mcp.tar.gz -C ~/.codex/mp-mcp.new --strip-components 1 &&
   rm -rf ~/.codex/mp-mcp && mv ~/.codex/mp-mcp.new ~/.codex/mp-mcp &&
   rm -f ~/.codex/mp-mcp.tar.gz &&
   { codex plugin marketplace remove forum-ai-mp-mcp >/dev/null 2>&1; codex plugin marketplace add ~/.codex/mp-mcp; } &&
   codex plugin add mp-mcp@forum-ai-mp-mcp &&
   { codex mcp remove materials-project >/dev/null 2>&1 || true; } &&
   cat >> ~/.codex/config.toml << 'EOF'

   [mcp_servers.materials-project]
   url = "https://mp.forum-ai.org/mcp"
   http_headers = { "X-API-KEY" = "YOUR_MP_KEY" }
   EOF
   ```

   This installs the Materials Project skill and connects Codex to the server with your key. It does not need git or the Xcode developer tools. Running it again with your key is safe, and it is also how you update. If the terminal says the `codex` command is not found, [install Codex](https://developers.openai.com/codex/cli) and run the block again.

2. **In a terminal**, run `codex`. **Inside Codex**, type `/mcp` and confirm **materials-project** is listed as connected.

**Remove it**

1. **In a terminal** (macOS or Linux), run:

   ```bash
   codex plugin remove mp-mcp@forum-ai-mp-mcp
   codex plugin marketplace remove forum-ai-mp-mcp
   codex mcp remove materials-project
   rm -rf ~/.codex/mp-mcp
   ```

### Antigravity

Antigravity CLI is Google's successor to Gemini CLI; Google moved its free and Google AI Pro and Ultra users to it in June 2026 ([announcement](https://developers.googleblog.com/an-important-update-transitioning-gemini-cli-to-antigravity-cli)).

**Add it**

1. **In a terminal** (macOS or Linux), paste this block and press Enter:

   ```bash
   curl -fsSL --create-dirs -o ~/.gemini/config/mp-mcp.tar.gz https://github.com/forum-ai/mp-mcp/archive/refs/heads/main.tar.gz &&
   rm -rf ~/.gemini/config/mp-mcp.new && mkdir -p ~/.gemini/config/mp-mcp.new ~/.gemini/config/plugins &&
   tar -xzf ~/.gemini/config/mp-mcp.tar.gz -C ~/.gemini/config/mp-mcp.new --strip-components 1 &&
   rm -rf ~/.gemini/config/plugins/mp-mcp && mv ~/.gemini/config/mp-mcp.new ~/.gemini/config/plugins/mp-mcp &&
   rm -f ~/.gemini/config/mp-mcp.tar.gz
   ```

   This installs the plugin for both the Antigravity CLI and the Antigravity app. It does not need git or the Xcode developer tools. Run this block again any time to update. The plugin arrives switched off.

2. Turn on **Materials Project**. **In the Antigravity app**, open **Customizations → Installed** and switch it on. **For the Antigravity CLI**, run `agy` in a terminal, type `/plugin`, and switch it on (if `agy` is not installed, see the [Antigravity getting started guide](https://antigravity.google/docs/getting-started)).
3. **In Antigravity**, paste your API key when asked.

**Remove it**

1. **In a terminal** (macOS or Linux), run:

   ```bash
   { agy plugin uninstall mp-mcp >/dev/null 2>&1 || true; } && rm -rf ~/.gemini/config/plugins/mp-mcp
   ```

### Other platforms

Steps for Gemini CLI, VS Code and Cursor are in [Installation on other platforms](OTHER_PLATFORMS.md).

## Try it

Ask these in the app you just connected, in your own words if you like:

- "What is the band gap of GaN, and is it direct?"
- "Find stable lithium-containing oxides with a band gap between 2 and 4 eV, ranked by how stable they are."
- "Show me silicon's phonon band structure. Are there any unstable modes?"
- "Give me a CIF file of the conventional cell of rutile TiO2."

## Your key and your data

Each question goes, with your key, to the FORUM-AI team's server at `mp.forum-ai.org`. The server passes it to the Materials Project and keeps no copy of your key. It can only read Materials Project data; it can't change anything in your account.

## If something goes wrong

- **The app says it "needs your Materials Project API key".** The key is missing or mistyped. In Claude Code, type `/plugin`, open **Installed**, choose **Materials Project**, and enter the key again under its options. For Codex, run the block in [Codex step 1](#codex) again in a terminal, with the right key.
- **The app doesn't seem to know about the Materials Project.** Quit the app and open it again. In Claude Code, type `/mcp`: `plugin:mp-mcp:materials-project` should be in the list, marked connected.
- **An answer names no Materials Project IDs.** Ask the app to "use the Materials Project tools" and ask again.
- **A step above doesn't work in your app:** [open an issue](https://github.com/forum-ai/mp-mcp/issues) and say which app and which step.

## For developers

[DEPLOY.md](DEPLOY.md) covers the tools in detail, running the server on your own computer, deploying it, releasing new plugin versions, and development.
