# Installer

`tools/install_user_skills.py` installs one release for every coding client of
the current user, checks it, compares it and removes it. [Install](../install.md)
shows the usual path.

| Command | Effect |
| --- | --- |
| `plan` | print what `install` would do |
| `install --apply` | store the release and create the links |
| `verify` | compare files and links with the record of the install |
| `drift` | compare skills of the same name across client folders |
| `uninstall --apply` | remove the links and the store |
| `selftest` | run the installer's own tests |

Without `--apply`, `install` and `uninstall` only print what they would do.
`plan` and `install` accept `--tag`, `--repo` (an address to clone from, such as
your fork), `--home` and `--clients all`. `--home` works with every command
except `selftest`.

## What it writes

The installer clones the release at its tag and keeps the skills in a store
named after the tagged commit, under `~/.local/share/praetor-tools/skills/`.
Each client's skill folder gets one link per skill into that store. A manifest
beside the store records the SHA-256 of every file and every link.

`verify` fails on a changed, added or missing file and on a link that points
elsewhere. `uninstall` reports how many Peritia paths remain.

## Which skills it installs

A release that ships `install-set.txt` installs the skills named there, at most
129; Codex listed no more than that when measured on 2026-10-15. A release
without the file, such as v0.1.0, installs every skill it holds. `plan`,
`install` and `verify` print which of the two applied.

## drift

```bash
python3 tools/install_user_skills.py drift
```

`drift` changes nothing. For each name whose copies differ it lists the
locations, short SHA-256 digests and the first path that differs between the two
most common contents. Dangling links and links that leave a skill's folder are
left out of its digest and counted in the report. Besides each client's own
skill folder it scans `.copilot/skills`, `.pi/agent/skills`, the `.system` folder
in Codex's skill folder, and every set below `.claude/skills/synced`.

| Exit status | Meaning |
| --- | --- |
| 0 | all copies agree |
| 1 | copies differ |
| 2 | the scan ran out of time or a folder could not be read |

The whole scan has a budget of 30 seconds (`DRIFT_SCAN_SECONDS`), although one
blocking call can overrun it. The scan goes on after a folder error while time
remains and reports each error on stderr. A diagnostic starts with the path of
the folder. Two cases need explaining:

- When the time runs out, every synced set that was found but not yet scanned
  is listed as `not scanned`, with the limit and the elapsed time.
- When the type of an entry below `synced` cannot be read, its folder gets one
  error, and the scan goes on with the entries beside it.

With `--json` it prints one object:

| Key | Holds |
| --- | --- |
| `folders` | each folder's `path` and `status`: `scanned`, `absent`, `error` or `not scanned` |
| `summary` | the counts `drifting`, `shared` and `folders` |
| `drift` | each differing name with `first_difference` and `copies` |
| `skipped` | copies with skipped links, for names without drift |
| `errors` | one line per failed or unscanned folder |

Each copy has its full `digest`, its `locations` and its `skipped_links`. Only
folders that were read completely contribute to the counts. The docstring in
[`tools/install_user_skills.py`](https://github.com/plurano/peritia/blob/main/tools/install_user_skills.py)
lists the deadline checks.
