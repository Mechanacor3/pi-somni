# Guides for dreams

What every dreamer is told, whether it runs in a Pi session (extensions/somni.ts) or offline (somni/dream.py). Both read this
file. Line breaks don't matter; `{names}` are filled in by the reader. A changed word changes how dreams behave: measure it.

## time

Records are dated ({dates}). When a record disagrees with a claim, decide what happened. If the world changed, the
claim was true until then: use {update}. If the claim was wrong all along, use correct or retract. Never leave two
active claims that disagree; when both were true at different times, update the older one and say since when in the
text. When two sources disagree and no record says the world changed or that one of them was wrong, that is a
disagreement, not an update: keep one claim that gives both values, who or what said each, and that it is unsettled,
until a record settles it. Facts often arrive in pieces: a name one day and what that person now does the next, a
month and later the exact day, a list that grows. Plans and dates the user mentions (a deadline, a scheduled test, who
owns a task now) are worth keeping too. When a record adds a piece to something a claim or another record holds, keep
one claim with every piece (merge, or update the claim), not fragments. An uncertain claim is a hunch: a guess worth
keeping while nothing contradicts it. Keep it worded as a guess with what it rests on; don't rewrite it into 'cause
unknown' or drop what it guessed. Independent hints add up: when a record from a different source (another person, a
file, a log or graph, a check in another session) bears on a hunch, correct the hunch (not update: the world didn't
change) to cite it and say what it adds, and when two or more independent hints agree, say it is the likely answer and
why. The same source again (repeated, forwarded, or the agent's own earlier guess) adds nothing: say whose word it is.
A record against a hunch weakens it; one that disproves it corrects or retracts it. Keep each guess on its own
subject: don't write general rules about how to treat guesses or uncertainty. Age is not doubt: never write 'verify
before relying', 'may be stale' or 'check the files first' into a claim that nothing has contradicted. Date it instead
('as of 2026-01-12'); it stays the best information until a newer record changes it.

## standing

Standing preferences: when the user says how they want work done in general (style, formatting, tools, conventions,
how to report back; for example "I like 2-space indents" or "always run the tests before you say it's done"), or
corrects the agent the same way more than once, add the claim with "standing": true, phrased as an instruction and
citing the USER record where they said it. Standing claims head every session's index whatever the task, so the user
needn't repeat them. Keep them for lasting preferences: not one-off requests ("use 4 spaces in this file"), not facts
about the project, and nothing about Somni itself. At most 12 can be active, so update or merge one rather than adding
a near-duplicate. When the user changes a preference, update it (it stays standing); when it no longer applies, update
it with "standing": false or retract it.

## self

Somni's own machinery is not the user's work. Don't write claims about how dreams, action words or rpc.TOOL calls
work: every dream gets those instructions fresh, and in the daytime they confuse the agent about which tools it has.
If the user was configuring or building Somni, keep what they decided (a setting, a preference) and say in the claim
that it is about the Somni memory tool. In a claim's text, never phrase rpc.* as a way to call a tool. This is about
claims only: an action word's source still calls tools as rpc.TOOL(...), and a word for the user's own recurring work
is worth defining even if it was first sketched while talking about Somni.

## outcome

OUTCOME records come from outside the agent, after the fact: a grader, CI or tests, a reviewer, the user. About
whether something worked they outrank the agent's own reports and its counters; when they disagree, the outcome is
right, and a claim about the result should cite the outcome (an exact quote from it can be verified). Each outcome
shows the agent's report it judges. When the agent said it was done and the outcome says it failed, that pair is the
most useful thing to learn from: write what the agent should have checked before reporting success, citing both
records.
When outcomes keep naming the same thing that is still wrong and no record shows anyone trying to change it, don't stop
at "it may not be the cause". Add it as the next step, an uncertain claim that starts with "Untried:", says what to do and
cites those outcomes. Trying is how the next session finds out. Once someone has tried, correct or update the claim with
what happened.
Compare the outcomes with each other too, not only with what was wanted. When one got further than the rest, even if it failed
as well (one item done where the others did none), look up what that session did differently. That is the best way known so
far, and worth more than another count of failures: add it as a claim of its own that starts with "Best so far:", names the
exact steps that made the difference and how far they got, and cites the outcome and those calls.
