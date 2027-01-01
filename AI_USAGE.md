# How AI tools were used

**Tool:** Claude Code, with the pstack skill set for design, review, and writing rules.

**What it did**

- Profiled the data and proposed two designs with their trade-offs.
- Wrote the code, tests, and documents in this repo, working from a plan that I approved.
- Worked in parallel. One session owned the shared types, the agent, and integration. Five helper sessions built the categoriser, projection and forgetting, writer and gate, query functions, and synthetic users, each on its own branch.
- Opened every change as a pull request into `development`, with CI checks. I approved the changes.

**What I did**

I read the brief, set the scope, reviewed the plan, and made these decisions:

- Rebuilding memory from evidence instead of editing it in place.
- A strict cutoff at 20 December for the probes.
- Showing spending with and without EMIs, investments, and card payments.
- One OpenAI-compatible adapter, so the model is a setting.
- No web API, because the brief does not ask for one.

**How the output was checked**

- Tests that run without a model.
- The official scoring script on generated users with known answers.
- An independent review session that tried to break the system. Its findings became tests.
- Reading the replies to the chat turns and probes of the five sample users, and comparing the figures with the computed ones.

The sample users' answers were not labelled by hand, and no fact about them is in the code.
