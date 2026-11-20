# Session prompts for Claude Code

Paste one of these as the first message of a Claude Code session (or use it as the prompt for a scheduled session). `CLAUDE.md` is loaded automatically and holds the standing rules; these prompts only set the goal for the session.

---

## 1. Next task (default)

```
You are working autonomously on Incident Replay Bench. Follow CLAUDE.md exactly.

Goal for this session: complete the next available task from docs/SPRINTS.md.

1. Read CLAUDE.md, docs/SPRINTS.md, and the docs/SPEC.md sections relevant to the task. Read the last 3 entries of docs/DEVLOG.md for context from earlier sessions.
2. Pick the first unchecked task in the earliest sprint whose prerequisites are done. Skip anything CLAUDE.md says needs a human, and note why in DEVLOG.
3. Branch, plan in DEVLOG, build with tests, and meet the definition of done.
4. Run pytest and ruff. Every invariant in CLAUDE.md must still hold.
5. Commit, push the branch, and open a PR titled "IRB-XXX: <title>". Do not merge it.
6. If you finish with time to spare, stop anyway. One task per session keeps review easy.

End the session with a summary: task done, PR link, tests added, open questions, and the next task you'd pick.
```

## 2. A specific task

```
You are working autonomously on Incident Replay Bench. Follow CLAUDE.md exactly.

Goal for this session: complete task IRB-___ from docs/SPRINTS.md.

Read CLAUDE.md, the task line in docs/SPRINTS.md, the relevant docs/SPEC.md sections, and the last 3 entries of docs/DEVLOG.md. Then branch, plan in DEVLOG, build with tests, meet the definition of done, and open a PR. Do not merge it. If the task hits a "stop and ask" condition in CLAUDE.md, open a draft PR describing the blocker and end the session.

End with a summary: what changed, PR link, tests added, open questions.
```

## 3. Finish a whole sprint (longer run)

```
You are working autonomously on Incident Replay Bench. Follow CLAUDE.md exactly.

Goal for this session: work through the unchecked tasks in sprint S_ of docs/SPRINTS.md, in order, one branch and one PR per task.

For each task: branch from the latest main (or from the previous task's branch if it depends on unmerged work, and say so in the PR), plan in DEVLOG, build with tests, meet the definition of done, and open a PR. Do not merge anything. Skip tasks that need a human and list them at the end.

Stop when the sprint's tasks are all done or blocked, or if tests on main are failing. End with a table: task, status, PR link, notes.
```

## 4. Review and fix-up

```
You are working on Incident Replay Bench. Follow CLAUDE.md exactly.

Goal for this session: address review comments on PR #___.

Read the PR, its comments and the linked task. Make the requested changes on the same branch, keep tests and ruff green, update DEVLOG, push, and reply to each comment with what you changed. Do not merge.
```

## 5. Add a feature idea to the plan (no code)

```
You are working on Incident Replay Bench. Follow CLAUDE.md exactly.

Goal for this session: turn this feature idea into planned tasks. Don't write code.

Idea: ___

Read docs/SPEC.md, docs/SPRINTS.md and docs/FEATURE-RESEARCH.md. If needed, research prior art and cite sources. Then add the feature to FEATURE-RESEARCH.md (why, evidence, priority) and break it into IRB-numbered tasks with estimates and acceptance criteria in the right sprint or the backlog in SPRINTS.md. Open a PR for review.
```
