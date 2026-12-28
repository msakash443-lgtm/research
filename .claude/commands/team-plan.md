---
description: Planner proposes the next eligible plan.md tasks (read-only; claims nothing)
---

Use the `planner` subagent to propose the next eligible tasks from `plan.md`. Pass it any focus the user gave: $ARGUMENTS

Show its proposals unchanged. Then tell the human what is theirs to do: pick one, claim it in `plan.md` (`[~]`, `owner:`, UTC `since:`), and run `/team-build <TASK-ID>`. Do not claim, edit, or start anything yourself.
