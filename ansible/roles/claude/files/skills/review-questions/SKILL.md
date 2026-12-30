---
name: review-questions
description: Reviews a PR against my standard review questions and drafts inline comments for approval.
argument-hint: "[PR number or URL]"
disable-model-invocation: true
---

Review this PR: $ARGUMENTS. If no PR is given, review the current branch against its base.

1. Read the full diff and the related code. Do not change files or run builds.
2. Answer each question below that fits the change, including those with no problem.
3. Draft numbered inline comments with a file, a line and an importance.
4. Keep comments short, and informal, use contractions, don't assume you're
   correct, but instead ask the author questions.
5. Wait for my questions, and add only the drafts that I accept to the list.
6. When I say so, go through the list one comment at a time.
7. Never post comments before I approve the exact text and the review type.

## Questions

**Database and storage**

- Are database and object store operations as batched and transactional as possible?
- Do all queries use appropriate indexes?
- Are there any N+1 queries?
- Are there any deadlock concerns, in the database or in the code?
- Should generated IDs be UUID v7, so that they sort by creation time?

**Efficiency**

- Are there any linear time or slower operations that could be improved?

**Correctness and types**

- Is the code deterministic?
- Does the type system allow invalid states that it could prevent?
- Do unit tests cover happy paths, edge cases and failure modes?

**Duplication and clarity**

- Does each new type or helper duplicate existing code or a library that the repo already uses?
- Does the new code duplicate itself, including constants such as timeouts?
- What is each unfamiliar type for, and how is it used?
- Is this the best way to do it, or is there a more standard approach?

**Security and data**

- Could a malicious input or uploaded file get in through this path, and what could it do?
- Can one customer's data leak to another customer?
- Are secrets kept out of logs and off disk?
- Is authentication implemented securely and correctly?
- Is there an audit trail of changes to user data?

**Operations**

- Does the server implement graceful shutdown?
- Are any other Kubernetes best practices missed (for example, a readiness probe)?

**Questions the user asks about a proposed fix**

- Does the fix add a risk of its own?
- Can it be done more simply?
- Can it get the benefit without a large move of logic?
- How does it affect the other comments in the list?

**Error handling and observability**

- Do errors name relevant, human readable, IDs?
- Are context like non-sensative request params logged?
- When metrics or tracing are available, are they used and labeled with appropriate tags?
