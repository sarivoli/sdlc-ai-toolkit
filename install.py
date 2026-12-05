#!/usr/bin/env python3
"""Install the SDLC AI Toolkit for the current user.

    python install.py                 install / upgrade (safe to re-run)
    python install.py --dry-run       show what would change
    python install.py --set jira.site=https://acme.atlassian.net --set gitlab.group=acme
    python install.py --workspace ~/work      folder that holds your repos
    python install.py --code-graph codegraph  code graph to use: orbit (default) or codegraph
    python install.py --no-hooks      don't add git hooks to workspace repos
    python install.py --target all    also install into Claude Code, Cursor, Antigravity, Gemini CLI, Codex
    python install.py --uninstall     remove everything this installer added
    python install.py --no-auth-checks   skip the network checks of the post-install checklist
    python install.py --no-auth-setup    don't offer the guided git sign-in (`sdlc auth`) after installing
    python install.py --retire-vscode-mcp   VS Code 1.142+: drop old same-named servers from the profile mcp.json
Or one line: curl -fsSL https://raw.githubusercontent.com/sarivoli/sdlc-ai-toolkit/main/install.sh | bash

What it does for GitHub Copilot (user level, so it works in every workspace); other
editors get the same skills/agents/MCP servers in their own folders (see installer_targets.py):
  ~/.copilot/agents/          custom agents  (SDLC Orchestrator + specialists + reused community agents)
  ~/.copilot/skills/          agent skills   (toolkit skills + reused awesome-copilot skills)
  ~/.copilot/sdlc-toolkit/    config, templates, helper CLI, MANUAL_STEPS.md
  ~/.copilot/sdlc-journal/    personal work journal (kept on upgrade and uninstall)
  ~/.copilot/mcp-config.json  'atlassian', 'gitlab', 'gitlab-orbit' or 'codegraph', 'sdlc-ui' MCP servers (merged, backup kept).
                              VS Code < 1.142 also gets them in its profile mcp.json; 1.142+ (Copilot harness)
                              reads this file, so the installer keeps them out of mcp.json (no migration conflict).
  <workspace repos>/.git/hooks commit-msg + pre-push hooks (existing hooks are never overwritten)

Standard library only; Python 3.8+; Windows, macOS, Linux.
"""
from __future__ import annotations

import argparse
import configparser
import datetime as _dt
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import installer_targets as T

SRC = Path(__file__).resolve().parent
VERSION = (SRC / "VERSION").read_text(encoding="utf-8").strip() if (SRC / "VERSION").exists() else "dev"
MARKER = ".sdlc-toolkit"
PLACEHOLDERS = {
    ("jira", "site"): "your-company",
    ("gitlab", "group"): "your-group",
}

OK, WARN, INFO = "✅", "⚠️ ", "  ·"
# VS Code release that runs Copilot chat on the Copilot harness: it reads MCP servers from
# ~/.copilot/mcp-config.json and offers to *migrate* the profile mcp.json into it. Writing the
# same server names to both files makes that migration stop with a name conflict.
COPILOT_HARNESS_VSCODE = (1, 142)
CODE_GRAPHS = {"orbit": "GitLab Orbit", "codegraph": "CodeGraph"}


def write_lf(path: Path, text: str) -> None:
    """UTF-8 with LF line ends. (`Path.write_text(newline=...)` needs Python 3.10; we support 3.8.)"""
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


class Installer:
    def __init__(self, args):
        self.args = args
        self.dry = args.dry_run
        self.copilot_home = Path(args.copilot_home or os.environ.get("COPILOT_HOME") or Path.home() / ".copilot").expanduser()
        self.home = self.copilot_home / "sdlc-toolkit"
        self.manifest_path = self.home / "manifest.json"
        self.old_manifest = self._read_json(self.manifest_path)
        self.manifest = {"version": VERSION, "installed_at": _dt.datetime.now().isoformat(timespec="seconds"),
                         "skills": [], "agents": [], "mcp_servers": [], "vscode_mcp_servers": [], "hooks": [],
                         "source": str(SRC)}
        self.targets = self._resolve_targets(getattr(args, "target", None) or "auto")
        self.graph = "orbit"  # set in run() from --code-graph / [code_graph] provider
        self.done: list[str] = []
        self.manual: list[str] = []
        self.notes: list[str] = []
        self.checks: list[dict] = []
        self.hook_actions: dict[str, str] = {}
        self.hooks: list[dict] | None = None
        self._vscode_version: tuple | None | bool = False  # False = not looked up yet

    @staticmethod
    def _resolve_targets(spec: str) -> list:
        spec = spec.strip().lower()
        if spec == "auto":
            return T.detect()
        if spec == "all":
            return list(T.ALL)
        names = [s.strip() for s in spec.split(",") if s.strip()]
        bad = [n for n in names if n not in T.TARGETS]
        if bad:
            sys.exit(f"Unknown --target {', '.join(bad)}. Choose from: auto, all, {', '.join(T.ALL)}")
        return names

    # ------------------------------------------------------------ utils
    @staticmethod
    def _read_json(path: Path) -> dict:
        try:
            return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        except (json.JSONDecodeError, OSError):
            return {}

    def _write(self, path: Path, text: str):
        if self.dry:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        write_lf(path, text)

    def _backup(self, path: Path):
        if path.exists() and not self.dry:
            stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
            shutil.copy2(path, path.with_name(path.name + f".bak-{stamp}"))

    def _owned(self, kind: str, name: str) -> bool:
        return name in self.old_manifest.get(kind, [])

    # ------------------------------------------------------------ steps
    def check_prereqs(self):
        if sys.version_info < (3, 8):
            sys.exit("Python 3.8+ is required.")
        self.done.append(f"Python {sys.version.split()[0]}")
        if not shutil.which("git"):
            self.manual.append("Install Git and make sure `git` is on PATH, then re-run the installer.")
        ver = self.vscode_version()
        if ver:
            self.done.append(f"VS Code {'.'.join(map(str, ver))} found"
                             + (" (Copilot harness: MCP servers live in ~/.copilot/mcp-config.json)"
                                if ver >= COPILOT_HARNESS_VSCODE else ""))
        elif not (shutil.which("code") or shutil.which("code-insiders")):
            self.notes.append("VS Code CLI (`code`) not on PATH - fine, but make sure VS Code is up to date "
                              "(custom agents + agent skills need a recent version with GitHub Copilot Chat).")

    def sdlc_command(self) -> str:
        script = (self.home / "scripts" / "sdlc.py").as_posix()
        if os.name == "nt":
            launcher = "py -3" if shutil.which("py") else "python"
        else:
            exe = sys.executable
            launcher = exe if exe and " " not in exe else "python3"
        return f'{launcher} "{script}"'

    def substitute(self, text: str) -> str:
        return text.replace("@@SDLC@@", self.sdlc_command()).replace("@@TOOLKIT_HOME@@", self.home.as_posix())

    def install_core(self):
        for sub in ("templates", "scripts"):
            dst = self.home / sub
            if not self.dry:
                if dst.exists():
                    shutil.rmtree(dst)
                shutil.copytree(SRC / sub, dst, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        self._write(self.home / "toolkit.ini", (SRC / "config" / "toolkit.ini").read_text(encoding="utf-8"))
        self._write(self.home / "VERSION", VERSION + "\n")
        self._write(self.home / "USER_MANUAL.md", (SRC / "docs" / "USER_MANUAL.md").read_text(encoding="utf-8"))
        self.done.append(f"Config, templates and helper CLI -> {self.home}")

    def graph_provider(self, cp) -> str:
        value = cp.get("code_graph", "provider", fallback="orbit").strip().lower()
        if value not in CODE_GRAPHS:
            sys.exit(f"[code_graph] provider must be one of {', '.join(CODE_GRAPHS)}, got: {value}")
        return value

    @staticmethod
    def _ask_tty(prompt: str) -> str | None:
        """Answer typed in a terminal, also under `curl ... | bash` (stdin is the pipe). None: nobody to ask."""
        try:
            if not sys.stdout.isatty():
                return None
            if sys.stdin.isatty():
                return input(prompt).strip()
            if os.name == "nt":
                return None
            with open("/dev/tty", encoding="utf-8") as tty:
                print(prompt, end="", flush=True)
                return tty.readline().strip()
        except (AttributeError, ValueError, OSError, EOFError):
            return None

    def choose_code_graph(self):
        """--code-graph wins; else ask once in a terminal. The choice is saved like any --set override."""
        choice = self.args.code_graph
        if not choice:
            local = configparser.ConfigParser(interpolation=None)
            local.read(self.home / "toolkit.local.ini", encoding="utf-8")
            asked = local.has_option("code_graph", "provider") \
                or any(x.startswith("code_graph.provider=") for x in self.args.set or [])
            if asked or self.dry:
                return
            default = self.graph_provider(self.effective_config())
            number = list(CODE_GRAPHS).index(default) + 1
            answer = self._ask_tty(
                "\n  Which code graph should the agents use for impact analysis?\n"
                "    1) GitLab Orbit  - code graph from GitLab (npm @gitlab/orbit)\n"
                "    2) CodeGraph     - local code graph with a file watcher (npm @colbymchenry/codegraph)\n"
                f"  Choose 1 or 2 [{number}]: ")
            if answer is None:
                return
            choice = {"": default, "1": "orbit", "2": "codegraph"}.get(answer, answer.lower())
            if choice not in CODE_GRAPHS:
                print(f"  `{answer}` is not a choice; keeping {CODE_GRAPHS[default]}.")
                choice = default
        self.args.set = list(self.args.set or []) + [f"code_graph.provider={choice}"]

    def apply_overrides(self):
        local = self.home / "toolkit.local.ini"
        cp = configparser.ConfigParser(interpolation=None)
        cp.optionxform = str
        if local.exists():
            cp.read(local, encoding="utf-8")
        changed = False
        for item in self.args.set or []:
            if "=" not in item or "." not in item.split("=", 1)[0]:
                sys.exit(f"--set expects section.key=value, got: {item}")
            k, v = item.split("=", 1)
            section, key = k.split(".", 1)
            if not cp.has_section(section):
                cp.add_section(section)
            cp.set(section, key, v)
            changed = True
        if self.args.workspace:
            if not cp.has_section("workspace"):
                cp.add_section("workspace")
            cp.set("workspace", "root", str(Path(self.args.workspace).expanduser().resolve()))
            changed = True
        if changed and not self.dry:
            local.parent.mkdir(parents=True, exist_ok=True)
            with local.open("w", encoding="utf-8") as fh:
                fh.write("; Personal overrides for the SDLC toolkit (written by install.py --set / --workspace)\n")
                cp.write(fh)
            self.done.append(f"Personal overrides saved to {local}")

    def effective_config(self) -> configparser.ConfigParser:
        cp = configparser.ConfigParser(interpolation=None, inline_comment_prefixes=(" ;",))
        cp.optionxform = str
        files = [SRC / "config" / "toolkit.ini", self.home / "toolkit.local.ini"]
        cp.read([str(f) for f in files if f.exists()], encoding="utf-8")
        return cp

    def check_config(self, cp):
        missing = []
        for (section, key), placeholder in PLACEHOLDERS.items():
            if placeholder in cp.get(section, key, fallback=placeholder):
                missing.append(f"{section}.{key}")
        if missing:
            self.manual.append(
                "Set your team values (still placeholders: " + ", ".join(missing) + "). Either ask your team lead to edit "
                "`config/toolkit.ini` in the toolkit repo (recommended, applies to everyone), or for yourself run:\n"
                "      python install.py --set jira.site=https://<your-site>.atlassian.net --set jira.project_keys=PROJ "
                "--set gitlab.group=<your-group>")
        root = Path(cp.get("workspace", "root", fallback="~/work")).expanduser()
        if not root.exists():
            self.manual.append(f"Workspace folder `{root}` does not exist. Point it at the folder that contains your repos:\n"
                               "      python install.py --workspace <path-to-folder-with-your-repos>")
        return root

    def install_tree(self, kind: str, src_dir: Path, dst_dir: Path, pattern: str):
        installed = []
        for src in sorted(src_dir.glob(pattern)):
            name = src.name
            dst = dst_dir / name
            if dst.exists() and not self._owned(kind, name):
                is_ours = (dst / MARKER).exists() if dst.is_dir() else MARKER in dst.read_text(encoding="utf-8", errors="ignore")[:400]
                if not is_ours:
                    self.notes.append(f"{kind[:-1]} `{name}` already exists in {dst_dir} and was not installed by the toolkit - kept yours.")
                    continue
            if not self.dry:
                dst_dir.mkdir(parents=True, exist_ok=True)
                if src.is_dir():
                    if dst.exists():
                        shutil.rmtree(dst)
                    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
                    for md in dst.rglob("*.md"):
                        write_lf(md, self.substitute(md.read_text(encoding="utf-8")))
                    (dst / MARKER).write_text(f"installed by sdlc-ai-toolkit {VERSION}\n", encoding="utf-8")
                else:
                    text = self.substitute(src.read_text(encoding="utf-8"))
                    if text.startswith("---"):
                        end = text.find("\n---", 3)
                        text = text[: end + 4] + f"\n<!-- {MARKER} {VERSION} -->" + text[end + 4:]
                    write_lf(dst, text)
            installed.append(name)
        return installed

    def install_skills_agents(self):
        skills_dir = self.copilot_home / "skills"
        agents_dir = self.copilot_home / "agents"
        own_s = self.install_tree("skills", SRC / "skills", skills_dir, "*")
        ven_s = self.install_tree("skills", SRC / "vendor" / "awesome-copilot" / "skills", skills_dir, "*")
        own_a = self.install_tree("agents", SRC / "agents", agents_dir, "*.agent.md")
        ven_a = self.install_tree("agents", SRC / "vendor" / "awesome-copilot" / "agents", agents_dir, "*.agent.md")
        self.manifest["skills"] = own_s + ven_s
        self.manifest["agents"] = own_a + ven_a
        self.done.append(f"{len(own_s)} toolkit skills + {len(ven_s)} reused awesome-copilot skills -> {skills_dir}")
        self.done.append(f"{len(own_a)} toolkit agents + {len(ven_a)} reused awesome-copilot agents -> {agents_dir}")
        # remove things a previous version installed that no longer exist
        for kind, d in (("skills", skills_dir), ("agents", agents_dir)):
            for name in set(self.old_manifest.get(kind, [])) - set(self.manifest[kind]):
                p = d / name
                if p.exists() and not self.dry:
                    shutil.rmtree(p) if p.is_dir() else p.unlink()

    def orbit_mode(self, cp) -> str:
        """local (default): stdio server on this machine; remote: hosted GitLab endpoint; off."""
        if cp.get("orbit", "enabled", fallback="yes").lower() not in ("yes", "true", "1"):
            return "off"
        if cp.get("orbit", "mcp_endpoint", fallback="yes").lower() not in ("yes", "true", "1"):
            return "off"
        mode = cp.get("orbit", "mcp_mode", fallback="local").strip().lower()
        return mode if mode in ("local", "remote", "off") else "local"

    def orbit_local_server(self) -> dict:
        python = sys.executable or ("py" if sys.platform == "win32" else "python3")
        return {"type": "stdio", "command": python, "args": [str(self.home / "scripts" / "orbit_mcp.py")]}

    def codegraph_local_server(self, cp) -> dict:
        command = (self._codegraph_cli() or ["codegraph"])[0]
        args = ["serve", "--mcp"]
        if cp.get("codegraph", "telemetry", fallback="no").lower() not in ("yes", "true", "1"):
            args.append("--no-telemetry")
        return {"type": "stdio", "command": command, "args": args}

    def mcp_servers(self, cp) -> dict:
        servers = self._base_mcp(cp)
        mode = self.orbit_mode(cp)
        if self.graph_provider(cp) == "codegraph":
            servers["codegraph"] = self.codegraph_local_server(cp)
        elif mode == "local":
            servers["gitlab-orbit"] = self.orbit_local_server()
        elif mode == "remote":
            servers["gitlab-orbit"] = {"type": "http", "url": cp.get("orbit", "mcp_url", fallback=T.ORBIT_CLOUD_URL)}
        if self.ui_mode(cp) != "off":
            servers["sdlc-ui"] = self.ui_local_server()
        return servers

    def ui_mode(self, cp) -> str:
        """auto (default): panels in editors that support MCP Apps; on: always list the tools; off: no server."""
        mode = cp.get("ui", "mode", fallback="auto").strip().lower()
        return mode if mode in ("auto", "on", "off") else "auto"

    def ui_local_server(self) -> dict:
        python = sys.executable or ("py" if sys.platform == "win32" else "python3")
        return {"type": "stdio", "command": python, "args": [str(self.home / "scripts" / "sdlc_ui_mcp.py")]}

    def install_ui(self, cp):
        """The A2UI panel ships prebuilt in scripts/ui/ (copied by install_core); check it arrived intact."""
        if self.ui_mode(cp) == "off":
            self.done.append("Agent UI panels off ([ui] mode = off)")
            return
        bundle, meta = SRC / "scripts" / "ui" / "sdlc-ui.html", SRC / "scripts" / "ui" / "sdlc-ui.json"
        try:
            info = json.loads(meta.read_text(encoding="utf-8"))
            digest = hashlib.sha256(bundle.read_bytes()).hexdigest()
        except (OSError, ValueError):
            self.notes.append("Agent UI bundle scripts/ui/sdlc-ui.html is missing: panels stay off. "
                              "Rebuild it with `npm ci && npm run build` in ui/, then re-run the installer.")
            return
        if digest != info.get("sha256"):
            self.notes.append("scripts/ui/sdlc-ui.html does not match scripts/ui/sdlc-ui.json (edited by hand?). "
                              "Rebuild it in ui/ with `npm run build`.")
        a2 = info.get("a2ui", {})
        self.done.append(f"Agent UI panels (A2UI {a2.get('protocol', '1.0')}, @a2ui/lit {a2.get('lit', '?')}) -> "
                         f"`sdlc-ui` MCP server, shown in editors with MCP Apps (VS Code Copilot Chat, Cursor)")

    def _base_mcp(self, cp) -> dict:
        return {
            "atlassian": {"type": "http", "url": cp.get("mcp", "atlassian_url", fallback="https://mcp.atlassian.com/v1/mcp/authv2")},
            "gitlab": {"type": "http", "url": cp.get("mcp", "gitlab_url", fallback="https://gitlab.com/api/v4/mcp")},
        }

    def merge_mcp(self, path: Path, top_key: str, servers: dict, manifest_key: str):
        data = self._read_json(path) if path.exists() else {}
        raw = path.read_text(encoding="utf-8", errors="ignore").strip() if path.exists() else ""
        if raw and not data and raw != "{}":
            self.manual.append(f"{path} is not plain JSON (comments?). Add these servers by hand under \"{top_key}\":\n"
                               + json.dumps(servers, indent=2))
            return
        block = data.setdefault(top_key, {})
        added = []
        for name in set(self.old_manifest.get(manifest_key, [])) - set(servers):
            if name in block:  # ours from an earlier install, no longer wanted (e.g. [ui] mode = off)
                block.pop(name)
                self.done.append(f"Removed MCP server `{name}` from {path} (turned off in the config)")
        for name, conf in servers.items():
            if name in block and block[name] != conf and name not in self.old_manifest.get(manifest_key, []) \
                    and not T.is_orbit_legacy(name, block[name], conf):
                self.notes.append(f"MCP server `{name}` already exists in {path} with different settings - kept yours. "
                                  f"The agents expect a server named `{name}` ({T.describe(conf)}).")
                continue
            if name in block and T.is_orbit_legacy(name, block[name], conf):
                self.notes.append(f"`{name}` in {path} " + ("switched from the hosted GitLab endpoint to the local Orbit server."
                                  if T.is_orbit_cloud(block[name]) else "updated to the current local Orbit server entry."))
            url = T.server_url(conf)
            for other, oconf in block.items():
                if url and other != name and isinstance(oconf, dict) and T.server_url(oconf) == url:
                    self.notes.append(f"You also have `{other}` pointing at {url}. You can remove it to avoid duplicate tools.")
            block[name] = conf
            added.append(name)
        self._backup(path)
        self._write(path, json.dumps(data, indent=2) + "\n")
        self.manifest[manifest_key] = added
        if added:
            self.done.append(f"MCP servers {', '.join(added)} -> {path}")

    def vscode_user_dir(self) -> Path | None:
        if sys.platform == "win32":
            base = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
        elif sys.platform == "darwin":
            base = Path.home() / "Library" / "Application Support"
        else:
            base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
        for product in ("Code", "Code - Insiders"):
            d = base / product / "User"
            if d.exists():
                return d
        return None

    def vscode_version(self) -> tuple | None:
        """Installed VS Code version as a tuple, or None. SDLC_VSCODE_VERSION overrides (tests, odd setups)."""
        if self._vscode_version is not False:
            return self._vscode_version
        found = []
        forced = os.environ.get("SDLC_VSCODE_VERSION", "").strip()
        if forced:
            found.append(forced)
        else:
            for exe in ("code", "code-insiders"):
                path = shutil.which(exe)
                if not path:
                    continue
                try:
                    out = subprocess.run([path, "--version"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                         stderr=subprocess.DEVNULL, text=True, timeout=20).stdout.split()
                    if out:
                        found.append(out[0])
                except Exception:
                    pass
            if not found:
                for pkg in T.vscode_package_json_paths():
                    try:
                        found.append(json.loads(pkg.read_text(encoding="utf-8"))["version"])
                    except Exception:
                        continue
        versions = [v for v in (T.parse_version(f) for f in found) if v]
        self._vscode_version = max(versions) if versions else None
        return self._vscode_version

    def profile_mcp_mode(self, cp) -> str:
        """write | skip. auto (default): write the VS Code profile mcp.json only for VS Code older than the
        Copilot harness; newer VS Code reads ~/.copilot/mcp-config.json and would flag duplicates for migration."""
        val = cp.get("mcp", "write_vscode_profile_mcp", fallback="auto").strip().lower()
        if val in ("yes", "true", "1"):
            return "write"
        if val in ("no", "false", "0"):
            return "skip"
        ver = self.vscode_version()
        return "write" if ver and ver < COPILOT_HARNESS_VSCODE else "skip"

    def retire_profile_mcp(self, d: Path, servers: dict):
        """Take the toolkit's servers out of the VS Code profile mcp.json so the Copilot harness has nothing
        to migrate (it already reads them from ~/.copilot/mcp-config.json). Servers the user added by hand under
        the same name are left alone unless --retire-vscode-mcp is given."""
        path = d / "mcp.json"
        data = self._read_json(path)
        block = data.get("servers") if isinstance(data.get("servers"), dict) else {}
        ours_before = set(self.old_manifest.get("vscode_mcp_servers", []))
        removed, conflicts = [], []
        for name in ours_before - set(servers):  # ours, no longer wanted (e.g. the other code graph)
            if name in block:
                removed.append(name)
        for name, conf in servers.items():
            if name not in block:
                continue
            typed = T.shape_server(conf, "typed")
            if name in ours_before or T.same_server(block[name], typed) or T.is_toolkit_local(block[name]) \
                    or T.is_orbit_legacy(name, block[name], conf) or getattr(self.args, "retire_vscode_mcp", False):
                removed.append(name)
            else:
                conflicts.append(name)
        for name in conflicts:
            secret = T.has_literal_secret(block[name])
            self.notes.append(
                f"VS Code Customizations > Migrations lists `{name}` from {path}: that entry is yours and differs from the "
                f"toolkit's `{name}` in {(self.copilot_home / 'mcp-config.json').as_posix()}, so VS Code cannot migrate it. "
                "Copilot already uses the toolkit's entry - click **Ignore** on that group, or re-run the installer with "
                "`--retire-vscode-mcp` to remove the old entry (a backup is kept)."
                + (" It holds a token in plain text: revoke that token after removing it." if secret else ""))
        if removed:
            for name in removed:
                block.pop(name, None)
            self._backup(path)
            self._write(path, json.dumps(data, indent=2) + "\n")
            self.done.append(f"Removed {', '.join(removed)} from {path} - VS Code reads them from "
                             f"{(self.copilot_home / 'mcp-config.json').as_posix()} now (nothing left to migrate)")
        self.manifest["vscode_mcp_servers"] = []

    def install_mcp(self, cp):
        servers = self.mcp_servers(cp)
        self.merge_mcp(self.copilot_home / "mcp-config.json", "mcpServers",
                       {n: T.shape_server(c, "copilot-cli") for n, c in servers.items()}, "mcp_servers")
        d = self.vscode_user_dir()
        if self.profile_mcp_mode(cp) == "write":
            if d:
                self.merge_mcp(d / "mcp.json", "servers",
                               {n: T.shape_server(c, "typed") for n, c in servers.items()},
                               "vscode_mcp_servers")
            else:
                self.notes.append("VS Code user folder not found; skipped profile mcp.json.")
        elif d and (d / "mcp.json").exists():
            self.retire_profile_mcp(d, servers)
        self.manual.append(
            "Sign in to Jira and GitLab once (OAuth in your browser): reload VS Code, open Copilot Chat and type "
            "`/sdlc-connect`. It calls one harmless tool on `atlassian` and on `gitlab`; VS Code then asks you to "
            "**Allow** / sign in for each - approve in the browser. (`gitlab-orbit` and `sdlc-ui` are local and need "
            "no sign-in.) Git itself (clone/fetch/push) is a separate sign-in: run "
            f"`{self.sdlc_command()} auth` in a terminal if the checklist below shows it open.")

    # ------------------------------------------------------------ other editors
    def _is_ours(self, dst: Path, owned: list) -> bool:
        if dst.name in owned:
            return True
        if dst.is_dir():
            return (dst / MARKER).exists()
        return MARKER in dst.read_text(encoding="utf-8", errors="ignore")[:600]

    def install_other_targets(self, cp):
        servers = self.mcp_servers(cp)
        own_agents = sorted((SRC / "agents").glob("*.agent.md"))
        ven_agents = sorted((SRC / "vendor" / "awesome-copilot" / "agents").glob("*.agent.md"))
        names = T.name_map(own_agents + ven_agents)
        skill_roots = [SRC / "skills", SRC / "vendor" / "awesome-copilot" / "skills"]
        self.manifest["targets"] = {}
        for tgt in self.targets:
            if tgt == "copilot":
                continue
            spec = T.TARGETS[tgt]
            old = self.old_manifest.get("targets", {}).get(tgt, {})
            rec = {"skills": [], "agents": []}
            sk_dir = spec["skills"]
            adir_mode, adir = spec["agents"]

            def put_skill(name: str, writer):
                dst = sk_dir / name
                if dst.exists() and not self._is_ours(dst, old.get("skills", [])):
                    self.notes.append(f"[{tgt}] skill `{name}` already exists and is not ours - kept yours.")
                    return
                if not self.dry:
                    if dst.exists():
                        shutil.rmtree(dst)
                    writer(dst)
                    (dst / MARKER).write_text(f"installed by sdlc-ai-toolkit {VERSION}\n", encoding="utf-8")
                rec["skills"].append(name)

            def copy_skill(src: Path):
                def w(dst: Path):
                    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
                    for md in dst.rglob("*.md"):
                        write_lf(md, self.substitute(md.read_text(encoding="utf-8")))
                return w

            for root_dir in skill_roots:
                for src in sorted(root_dir.glob("*")):
                    if src.is_dir() and (src / "SKILL.md").exists():
                        put_skill(src.name, copy_skill(src))
            if adir_mode == "md":
                for src in own_agents + ven_agents:
                    sl, text = T.convert_agent(src, names, self.substitute(src.read_text(encoding="utf-8")))
                    dst = adir / f"{sl}.md"
                    if dst.exists() and not self._is_ours(dst, old.get("agents", [])):
                        self.notes.append(f"[{tgt}] agent `{sl}` already exists and is not ours - kept yours.")
                        continue
                    self._write(dst, text.rstrip("\n") + f"\n\n<!-- {MARKER} {VERSION} -->\n")
                    rec["agents"].append(dst.name)
            elif adir_mode == "skills":
                for src in own_agents:
                    sl, text = T.convert_agent(src, names, self.substitute(src.read_text(encoding="utf-8")))
                    put_skill(sl, lambda dst, text=text: (dst.mkdir(parents=True), write_lf(dst / "SKILL.md", text)))
            for kind, d in (("skills", sk_dir), ("agents", adir)):
                if d is None:
                    continue
                for name in set(old.get(kind, [])) - set(rec[kind]):
                    p = d / name
                    if p.exists() and not self.dry:
                        shutil.rmtree(p) if p.is_dir() else p.unlink()
            path, key, shape = spec["mcp"]
            if shape == "toml":
                self._toml_mcp(path, servers, rec)
            else:
                self.merge_mcp(path, key, {n: T.shape_server(c, shape) for n, c in servers.items()},
                               f"mcp:{tgt}")
            self.manifest["targets"][tgt] = rec
            self.done.append(f"{spec['label']}: {len(rec['skills'])} skills, {len(rec['agents'])} agents -> {sk_dir.parent}")
            self.manual.append(f"{spec['label']}: {spec['reload']}")

    def _toml_mcp(self, path: Path, servers: dict, rec: dict):
        text = path.read_text(encoding="utf-8") if path.exists() else ""
        new = T.toml_upsert(text, servers)
        if new != text:
            self._backup(path)
            self._write(path, new)
        mine = [n for n in servers if f'[mcp_servers."{n}"]' in new]
        self.manifest["mcp:codex"] = mine
        if mine:
            self.done.append(f"MCP servers {', '.join(mine)} -> {path}")

    def _codegraph_cli(self):
        sys.path.insert(0, str(SRC / "scripts"))
        try:
            import sdlc
            return sdlc.codegraph_command()
        except Exception:
            return [p for p in (shutil.which("codegraph"),) if p] or None
        finally:
            sys.path.pop(0)

    def install_codegraph_cli(self, cp):
        """Before the MCP configs are written, so they can point at the installed command."""
        if self.graph_provider(cp) != "codegraph":
            return
        if self._codegraph_cli():
            self.done.append(f"CodeGraph CLI already installed ({' '.join(self._codegraph_cli())})")
            return
        if self.dry:
            self.done.append("(dry run) would install CodeGraph CLI: npm install -g @colbymchenry/codegraph")
            return
        npm = shutil.which("npm")
        if npm and subprocess.run([npm, "install", "-g", "@colbymchenry/codegraph"], stdout=subprocess.DEVNULL,
                                  stderr=subprocess.PIPE, text=True).returncode == 0:
            self.done.append("CodeGraph CLI installed (npm @colbymchenry/codegraph)")
        else:
            self.manual.append("Install the CodeGraph CLI (impact analysis uses its code graph), then re-run the installer:\n"
                               "      npm install -g @colbymchenry/codegraph      (needs Node.js)")

    def install_codegraph(self, cp, root: Path):
        if cp.get("codegraph", "auto_index", fallback="yes").lower() in ("yes", "true", "1") and not self.dry \
                and root.exists() and self._codegraph_cli():
            print(f"  Indexing {root} with CodeGraph (large folders take a few minutes) ...", flush=True)
            env = dict(os.environ, SDLC_TOOLKIT_HOME=str(self.home), SDLC_WORKSPACE_ROOT=str(root))
            proc = subprocess.run([sys.executable, str(self.home / "scripts" / "sdlc.py"), "graph", "index"],
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env,
                                  encoding="utf-8", errors="replace")
            self.done.append(f"CodeGraph index for workspace folder {root}: "
                             + ("done" if proc.returncode == 0 else "failed (run `sdlc graph index`)"))
        self.manual.append(
            "CodeGraph runs locally (no sign-in): the `codegraph` MCP server serves the graph of the folder your editor "
            "has open (stored in <folder>/.codegraph, kept out of git). To index another folder run there: "
            f"`{self.sdlc_command()} graph index`.")

    def install_orbit(self, cp, root: Path):
        if cp.get("orbit", "enabled", fallback="yes").lower() not in ("yes", "true", "1"):
            return
        if self._orbit_cli():
            self.done.append(f"GitLab Orbit CLI already installed ({' '.join(self._orbit_cli())})")
        elif self.dry:
            self.done.append("(dry run) would install GitLab Orbit CLI: npm install -g @gitlab/orbit")
        else:
            npm = shutil.which("npm")
            ok = False
            if npm and cp.get("orbit", "install_method", fallback="npm") == "npm":
                ok = subprocess.run([npm, "install", "-g", "@gitlab/orbit"], stdout=subprocess.DEVNULL,
                                    stderr=subprocess.PIPE, text=True).returncode == 0
            if ok:
                self.done.append("GitLab Orbit CLI installed (npm @gitlab/orbit)")
            else:
                self.manual.append(
                    "Install the GitLab Orbit CLI (impact analysis uses its code graph):\n"
                    "      npm install -g @gitlab/orbit      (needs Node.js)\n"
                    '      or: curl -fsSL "https://gitlab.com/gitlab-org/orbit/knowledge-graph/-/raw/main/install.sh" | bash')
        if cp.get("orbit", "auto_index", fallback="yes").lower() in ("yes", "true", "1") and not self.dry \
                and root.exists():
            env = dict(os.environ, SDLC_TOOLKIT_HOME=str(self.home), SDLC_WORKSPACE_ROOT=str(root))
            proc = subprocess.run([sys.executable, str(self.home / "scripts" / "sdlc.py"), "orbit", "index", "--", "--async"],
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env, encoding="utf-8")
            self.done.append(f"Orbit graph for workspace folder {root}: " + ("indexing started" if proc.returncode == 0 else "index not started (run `sdlc orbit index`)"))
        mode = self.orbit_mode(cp)
        if mode == "local":
            self.manual.append(
                "GitLab Orbit runs locally (no GitLab sign-in needed for it): the `gitlab-orbit` MCP server is "
                f"`{self.home.as_posix()}/scripts/orbit_mcp.py`, which serves the code graph of the folder your editor has open "
                "(stored in <folder>/.sdlc/orbit) and starts indexing it the first time. To check: `/sdlc-connect` in Copilot "
                "Chat, or ask Copilot to call `orbit_status`. "
                f"To index another folder by hand run there: `{self.sdlc_command()} orbit index`.")
        elif mode == "remote":
            self.manual.append(
                "Orbit graphs are per workspace folder (stored in <folder>/.sdlc/orbit). When you open another folder, "
                f"run once there: `{self.sdlc_command()} orbit index`. The hosted `gitlab-orbit` MCP server needs Orbit turned on "
                "for your GitLab group and an OAuth sign-in on first use.")

    def _orbit_cli(self):
        sys.path.insert(0, str(SRC / "scripts"))
        try:
            import sdlc
            return sdlc.orbit_command()
        except Exception:
            return [p for p in (shutil.which("orbit"),) if p] or None
        finally:
            sys.path.pop(0)

    def install_hooks(self, root: Path):
        if self.args.no_hooks:
            self.manifest["hooks"] = list(self.old_manifest.get("hooks", []))  # still ours: keep for uninstall
            self.notes.append("Git hooks skipped (--no-hooks). Add later: " + self.sdlc_command() + " install-hooks")
            return
        if not root.exists() or self.dry:
            return
        env = dict(os.environ, SDLC_TOOLKIT_HOME=str(self.home))
        proc = subprocess.run([sys.executable, str(self.home / "scripts" / "sdlc.py"), "install-hooks"],
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env, encoding="utf-8")
        repos = [ln for ln in proc.stdout.splitlines() if ln.startswith("[sdlc] hooks installed")]
        for ln in proc.stdout.splitlines():
            parts = ln.split(" ", 4)
            if ln.startswith("[sdlc] hook ") and len(parts) == 5:
                self.hook_actions[parts[4]] = parts[2]  # path -> installed | updated | unchanged | foreign
        for ln in proc.stdout.splitlines():
            if ln.startswith("[sdlc] MANUAL:"):
                self.manual.append(ln.replace("[sdlc] MANUAL:", "Git hooks -").strip())
        self.manifest["hooks"] = [ln.split(" in ", 1)[1] for ln in repos]
        self.done.append(f"commit-msg + pre-push hooks in {len(repos)} repo(s) under {root}")
        if not repos:
            self.notes.append(f"No git repos found under {root}. Clone your repos there, then run: {self.sdlc_command()} install-hooks")

    def optional_tools(self):
        missing = [t for t in ("ruff", "bandit") if not shutil.which(t)]
        if missing:
            self.manual.append(f"Optional but recommended - install the quality tools the gate uses: "
                               f"`pip install {' '.join(missing)}` (or add them to your buildout / dev requirements). "
                               "Missing tools are reported as 'missing', never as passed.")

    def post_install_checklist(self, root: Path):
        """Orbit index (mandatory), git auth, Jira auth - checked, never prompting, quick timeouts."""
        script = self.home / "scripts" / "sdlc.py"
        home = self.home
        if not script.exists():  # dry run before the first install
            script, home = SRC / "scripts" / "sdlc.py", SRC
        cmd = [sys.executable, str(script), "checklist", "--json"]
        if self.dry or getattr(self.args, "no_auth_checks", False):
            cmd.append("--offline")
        env = dict(os.environ, SDLC_TOOLKIT_HOME=str(home), SDLC_WORKSPACE_ROOT=str(root),
                   GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never")
        try:
            proc = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  text=True, encoding="utf-8", errors="replace", env=env, timeout=150)
            self.checks = json.loads(proc.stdout)
        except Exception:
            self.checks = []
        if not self.checks:
            self.checks = [{"name": n, "title": t, "ok": False, "mark": "[?]", "summary": "check could not run",
                            "steps": [f"Run: {self.sdlc_command()} checklist"]}
                           for n, t in (("orbit", "Code graph index (MANDATORY - required to save tokens)"),
                                        ("git", "Git authentication"), ("jira", "Jira authentication"))]

    def offer_auth_setup(self, root: Path) -> bool:
        """When run in a terminal and git cannot reach the workspace remotes, offer the guided sign-in
        (`sdlc auth`) right away instead of leaving it as a manual step. Returns True if it ran."""
        git_item = next((c for c in self.checks if c.get("name") == "git"), None)
        if self.dry or getattr(self.args, "no_auth_checks", False) or getattr(self.args, "no_auth_setup", False) \
                or not git_item or git_item.get("ok") or git_item.get("state") == "unverified":
            return False
        try:
            interactive = sys.stdin.isatty() and sys.stdout.isatty()
        except (AttributeError, ValueError):
            interactive = False
        if not interactive:
            return False
        print(f"\n  Git cannot reach your repos without a password yet: {git_item.get('summary', '')}")
        try:
            answer = input("  Set up git sign-in now (guided, opens your browser)? [Y/n] ").strip().lower()
        except EOFError:
            return False
        if answer not in ("", "y", "yes"):
            return False
        env = dict(os.environ, SDLC_TOOLKIT_HOME=str(self.home), SDLC_WORKSPACE_ROOT=str(root))
        subprocess.run([sys.executable, str(self.home / "scripts" / "sdlc.py"), "auth", "--folder", str(root)], env=env)
        return True

    def hooks_report(self, root: Path):
        """Every hook the toolkit installs or that affects it, with this run's status."""
        script, home = self.home / "scripts" / "sdlc.py", self.home
        if not script.exists():
            script, home = SRC / "scripts" / "sdlc.py", SRC
        env = dict(os.environ, SDLC_TOOLKIT_HOME=str(home), SDLC_WORKSPACE_ROOT=str(root))
        try:
            proc = subprocess.run([sys.executable, str(script), "hooks", "--json"], stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
                                  errors="replace", env=env, timeout=60)
            rows = json.loads(proc.stdout)
        except Exception:
            self.hooks = None
            return
        for r in rows:
            done = self.hook_actions.get(r.get("path", ""))
            if done in ("installed", "updated", "unchanged") and r["status"] == "installed":
                r["status"] = done
            elif r["status"] == "missing" and self.args.no_hooks:
                r["note"] = "not installed (--no-hooks)"
        self.hooks = rows

    def _hook_lines(self, markdown: bool) -> list[str]:
        note = ("The toolkit installs only git hooks (commit-msg, pre-push) in workspace repos. It installs no "
                "global git hooks, editor/agent hooks, shell hooks or scheduled jobs.")
        rows = self.hooks or []
        if not rows:
            return ["No hooks: no git repos in the workspace yet.", "", note]
        out = []
        if markdown:
            out += ["| Hook | Type | Trigger | Status | Path |", "|---|---|---|---|---|"]
            out += [f"| `{r['name']}` | {r['type']} | {r['event']} | {r['status']}"
                    + (f" - {r['note']}" if r.get("note") else "") + f" | `{r['path']}` |" for r in rows]
        else:
            for r in rows:
                out.append(f"- [{r['status']}] {r['name']} ({r['type']}) - {r['event']}")
                out.append(f"    {r['path']}" + (f"  ({r['note']})" if r.get("note") else ""))
        return out + ["", note]

    def _checklist_lines(self) -> list[str]:
        out = []
        for i, it in enumerate(self.checks, 1):
            out.append(f"{i}. {it['mark']} **{it['title']}** - {it['summary']}")
            if not it.get("ok"):
                out += [f"   - {s}" for s in it.get("steps", [])]
        return out

    def report_data(self) -> dict:
        """The installation report as data (install-report.json): read by the `sdlc-ui` panels."""
        return {"version": VERSION, "installed_at": self.manifest["installed_at"], "dry_run": self.dry,
                "code_graph": self.graph,
                "source": str(SRC), "targets": list(self.targets), "done": list(self.done),
                "manual": list(self.manual), "notes": list(self.notes), "checklist": list(self.checks or []),
                "hooks": list(self.hooks or [])}

    def finish(self):
        if "copilot" in self.targets:
          self.manual.append("Reload VS Code (`Developer: Reload Window`). In Copilot Chat open the agent picker: you should see "
                           "**SDLC Orchestrator**. Type `/` to see the skills (e.g. `/jira-ticket-digest`).")
        if "copilot" in self.targets:
          self.manual.append("Copilot Business/Enterprise: your org admin must allow **MCP servers in Copilot** (and agent mode) "
                           "in GitHub organization Copilot policies, otherwise the Jira/GitLab tools stay disabled.")
        self.manual.append(f"Check everything at any time: `{self.sdlc_command()} doctor`")
        report = ["# SDLC AI Toolkit - installation report", "",
                  f"Version {VERSION} · {self.manifest['installed_at']}", ""]
        if self.checks:
            report += ["## Post-install checklist", "",
                       "Finish these three before your first ticket. The code graph index is **mandatory**: ticket analysis "
                       "stops and asks you to index first, because without it the agents read far more code (tokens).", ""]
            report += self._checklist_lines()
            report += ["", "`[x]` done · `[ ]` to do · `[~]` in progress · `[?]` not verifiable automatically. "
                       f"Re-check any time: `{self.sdlc_command()} checklist`", ""]
        if self.hooks is not None:
            report += ["## Hooks on this system", ""] + self._hook_lines(markdown=True)
            report += ["", f"List them any time: `{self.sdlc_command()} hooks`", ""]
        report += ["## Done", ""]
        report += [f"- {d}" for d in self.done]
        report += ["", "## Manual steps (do these now)", ""]
        report += [f"{i}. {m}" for i, m in enumerate(self.manual, 1)]
        if self.notes:
            report += ["", "## Notes", ""] + [f"- {n}" for n in self.notes]
        report += ["", f"User manual: {(self.home / 'USER_MANUAL.md').as_posix()}", ""]
        text = "\n".join(report)
        self._write(self.home / "MANUAL_STEPS.md", text)
        data = self.report_data()
        self._write(self.home / "install-report.json", json.dumps(data, indent=2) + "\n")
        if getattr(self.args, "report_json", None):  # also in a dry run: the agent UI previews it
            out = Path(self.args.report_json).expanduser()
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        self._write(self.manifest_path, json.dumps(self.manifest, indent=2) + "\n")
        print("\n" + "=" * 72)
        print(f"  SDLC AI Toolkit {VERSION} {'(dry run - nothing written)' if self.dry else 'installed'}")
        print("=" * 72)
        for d in self.done:
            print(f" {OK} {d}")
        print("\n  ACTION REQUIRED - manual steps:")
        for i, m in enumerate(self.manual, 1):
            print(f"  {WARN}{i}. {m}")
        for n in self.notes:
            print(f" {INFO} {n}")
        if self.checks:
            print("\n  POST-INSTALL CHECKLIST - finish before your first ticket (code graph index is MANDATORY to save tokens):")
            for ln in self._checklist_lines():
                print(("  " + ln).replace("**", ""))
            print(f"  [x] done  [ ] to do  [~] in progress  [?] not verifiable automatically. "
                  f"Re-check: {self.sdlc_command()} checklist")
        if self.hooks is not None:
            print("\n  HOOKS ON THIS SYSTEM (installed / updated / unchanged / missing):")
            for ln in self._hook_lines(markdown=False):
                print("  " + ln if ln else "")
            print(f"  List them any time: {self.sdlc_command()} hooks")
        print(f"\n  This report is saved at {(self.home / 'MANUAL_STEPS.md').as_posix()}")

    def run(self):
        self.check_prereqs()
        self.install_core()
        self.choose_code_graph()
        self.apply_overrides()
        cp = self.effective_config()
        if self.dry:  # nothing was saved: preview the requested code graph anyway
            for item in self.args.set or []:
                if item.startswith("code_graph.provider="):
                    if not cp.has_section("code_graph"):
                        cp.add_section("code_graph")
                    cp.set("code_graph", "provider", item.split("=", 1)[1])
        self.graph = self.graph_provider(cp)
        self.done.append(f"Code graph: {CODE_GRAPHS[self.graph]} (change with --code-graph orbit|codegraph)")
        root = self.check_config(cp)
        self.install_codegraph_cli(cp)
        if "copilot" in self.targets:
            self.install_skills_agents()
            self.install_mcp(cp)
        self.install_other_targets(cp)
        if self.graph == "codegraph":
            self.install_codegraph(cp, root)
        else:
            self.install_orbit(cp, root)
        self.install_ui(cp)
        self.install_hooks(root)
        self.optional_tools()
        self.post_install_checklist(root)
        if self.offer_auth_setup(root):
            self.post_install_checklist(root)
        self.hooks_report(root)
        self.finish()

    # ------------------------------------------------------------ uninstall
    def uninstall(self):
        m = self.old_manifest
        if not m:
            print("Nothing to uninstall (no manifest found).")
            return
        for kind in ("skills", "agents"):
            for name in m.get(kind, []):
                p = self.copilot_home / kind / name
                if p.exists():
                    shutil.rmtree(p) if p.is_dir() else p.unlink()
        for tgt, rec in m.get("targets", {}).items():
            spec = T.TARGETS.get(tgt)
            if not spec:
                continue
            for kind, d in (("skills", spec["skills"]), ("agents", spec["agents"][1])):
                for name in rec.get(kind, []):
                    p = d / name if d else None
                    if p and p.exists():
                        shutil.rmtree(p) if p.is_dir() else p.unlink()
            path, key, shape = spec["mcp"]
            if shape == "toml":
                if path.exists():
                    path.write_text(T.toml_strip(path.read_text(encoding="utf-8")), encoding="utf-8")
            else:
                data = self._read_json(path)
                if data.get(key):
                    for name in m.get(f"mcp:{tgt}", []):
                        data[key].pop(name, None)
                    self._backup(path)
                    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        for path, key, mk in ((self.copilot_home / "mcp-config.json", "mcpServers", "mcp_servers"),
                              ((self.vscode_user_dir() or Path("/nonexistent")) / "mcp.json", "servers", "vscode_mcp_servers")):
            data = self._read_json(path)
            if data.get(key):
                for name in m.get(mk, []):
                    data[key].pop(name, None)
                self._backup(path)
                path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        for repo in m.get("hooks", []):
            hooks = Path(repo) / ".git" / "hooks"
            for name in ("commit-msg", "pre-push"):
                h = hooks / name
                if h.exists() and "sdlc-ai-toolkit" in h.read_text(encoding="utf-8", errors="ignore"):
                    h.unlink()
        local = self.home / "toolkit.local.ini"
        keep = local.read_text(encoding="utf-8") if local.exists() else None
        shutil.rmtree(self.home, ignore_errors=True)
        if keep:
            self.home.mkdir(parents=True, exist_ok=True)
            local.write_text(keep, encoding="utf-8")
        print("SDLC AI Toolkit removed (your toolkit.local.ini was kept). Restart your editor(s).")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--uninstall", action="store_true")
    ap.add_argument("--set", action="append", metavar="SECTION.KEY=VALUE", help="personal config override (repeatable)")
    ap.add_argument("--workspace", help="folder containing your repos")
    ap.add_argument("--code-graph", choices=list(CODE_GRAPHS),
                    help="code graph the agents use (default: orbit; asked once when run in a terminal)")
    ap.add_argument("--no-hooks", action="store_true")
    ap.add_argument("--no-auth-checks", action="store_true",
                    help="post-install checklist: skip the network checks (git remotes, Jira API)")
    ap.add_argument("--no-auth-setup", action="store_true",
                    help="don't offer the guided git sign-in after installing (it is only offered in a terminal)")
    ap.add_argument("--retire-vscode-mcp", action="store_true",
                    help="VS Code 1.142+: also remove your own same-named atlassian/gitlab/... entries from the VS Code "
                         "profile mcp.json (backup kept) so Customizations > Migrations has nothing left to flag")
    ap.add_argument("--target", default="auto", metavar="EDITORS",
                    help="editors to install into: auto (default: Copilot + every editor found), all, or a comma list of "
                         + ", ".join(T.ALL))
    ap.add_argument("--report-json", metavar="FILE",
                    help="also write the installation report as JSON to FILE (works with --dry-run)")
    ap.add_argument("--copilot-home", help=argparse.SUPPRESS)
    args = ap.parse_args()
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except Exception:
            pass
    inst = Installer(args)
    inst.uninstall() if args.uninstall else inst.run()


if __name__ == "__main__":
    main()
