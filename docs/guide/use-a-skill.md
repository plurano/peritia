# Use a skill

A skill is a folder with a `SKILL.md`: a name, a description and instructions.
Your client reads the name and description of every installed skill. It reads
the instructions only when it loads the skill.

## Let the agent choose

Describe the task as you normally would. The agent compares it with the
descriptions and loads a skill that fits. For example:

| You ask | Skill that fits |
| --- | --- |
| "This test fails about one run in ten. Find out why." | `systematic-debugging` |
| "Is this diff ready to merge?" | `brooks-review` |
| "I have never seen this repository. Where should I start reading?" | `codebase-recon` |
| "How long will this migration take us?" | `progressive-estimation` |

The choice is the model's, so it can miss a skill or load one you did not
expect.

## Ask for one by name

Name the skill when you want to be sure:

```text
Use the systematic-debugging skill to find out why this test is flaky.
```

Many clients also offer a command or a menu for installed skills. Look in your
client's own documentation for its form.

## Check what an agent would read

Skills are instructions to a program that can run commands, so read one before
you rely on it. Each entry in the [library](../skills/library.md) links to its
folder:

- `SKILL.md` holds the instructions.
- An imported skill has an `ORIGIN.md` naming the upstream, pinned commit
  and local changes. Its licence file holds the upstream terms.
- A skill written here records `upstream: own`. See
  [Skill folder and licences](../reference/skill-folder.md) for its terms.

## If a skill does not load

1. Run `python3 tools/install_user_skills.py verify` in the repository. It
   fails when a file or a link has changed since the install.
2. Start a new session, so that your client reads its skill folders again.
3. Check for a skill of the same name that was there before. The installer
   leaves it in place and reports a collision.
4. Run `python3 tools/install_user_skills.py drift` to compare skills of the
   same name across your clients.
