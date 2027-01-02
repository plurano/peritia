# Install

The installer sets up one tagged release for every coding client it finds on
your machine. It needs Git and Python 3.10 or later, on Windows Python 3.12 or
later, and no Python packages.

## Install for all your clients

1. Get the repository:

    ```bash
    git clone https://github.com/plurano/peritia.git
    cd peritia
    ```

2. Print the plan. This writes nothing; it lists the clients it found and the
   links it would create:

    ```bash
    python3 tools/install_user_skills.py plan --tag v0.2.0
    ```

3. Install, then check the result:

    ```bash
    python3 tools/install_user_skills.py install --tag v0.2.0 --apply
    python3 tools/install_user_skills.py verify
    ```

4. Start a new session in your client. [Use a skill](guide/use-a-skill.md)
   shows how to try one.

Release v0.2.0 installs the 19 skills of the [install set](skills/index.md). Coming
from v0.1.0, you gain `front-page`; [Update or remove](#update-or-remove) has the
steps.

## Install as a Claude Code plugin

Claude Code can install the [install set](skills/index.md) by itself, without a
clone and without Python. In a session, on version 2.1.275 or later:

```text
/plugin install peritia --marketplace plurano/peritia
```

In a shell, on version 2.1.292 or later:

```bash
claude plugin install peritia --marketplace plurano/peritia
```

Claude Code then lists each skill with the prefix `peritia:`. The plugin follows
the main branch, so it can be ahead of the latest release. Use either the plugin
or the installer for Claude Code, not both, or the shared skills load twice.

To see the skills and what they cost in tokens, or to remove them:

```bash
claude plugin details peritia@peritia
claude plugin uninstall peritia@peritia
```

## Supported clients

Each client gets one link per skill in its own user folder. A client that is
not installed is skipped.

| Client | Folder |
| --- | --- |
| Antigravity | `~/.gemini/config/skills` |
| Claude Code | `~/.claude/skills` |
| Codex | `$CODEX_HOME/skills`, by default `~/.codex/skills` |
| Gemini CLI | `~/.gemini/skills` |
| opencode | `~/.agents/skills` |

The installer never replaces an existing entry of the same name; it reports the
collision and skips it. On Windows, where a symbolic link needs developer mode
or administrator rights, a refused link becomes a directory junction and the
output says so.

## Use one skill in one project

A skill is a plain folder, so you can also copy it. This is the way to use a
skill from the [whole library](skills/library.md) that is not in the install
set. From your project, with Claude Code's project folder as the example:

```bash
mkdir -p .claude/skills
cp -r ../peritia/skills/security-bounty-hunter .claude/skills/
```

Copy the whole folder to keep `ORIGIN.md` and any upstream licence file.
For skills written here, see [Skill folder and licences](reference/skill-folder.md).

## Update or remove

For a plugin installation, refresh the marketplace and the plugin, then
restart Claude Code to load the change.

```bash
claude plugin marketplace update peritia
claude plugin update peritia@peritia
```

The installer keeps one copy of the skills, which the links point to. Removing
an install deletes that copy, with every change you made in it. Check it first,
and save what you want to keep outside of it:

```bash
python3 tools/install_user_skills.py verify
```

`verify` names each file that was added, changed or lost since the install. Then
remove the links and the copy:

```bash
python3 tools/install_user_skills.py uninstall --apply
```

Without `--apply` it only prints what it would remove.

To move to another release, update your clone first with `git pull`. The first
installer does not know the install set and would link every skill of a newer
release. Then check and uninstall as above, because the installer refuses to
install over an existing copy, and run `plan`, `install` and `verify` as in steps
2 and 3 with the new tag. Releases are listed on
[GitHub](https://github.com/plurano/peritia/releases).

The [installer reference](reference/installer.md) covers every command.
