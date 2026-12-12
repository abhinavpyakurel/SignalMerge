# SignalMerge Engineering Rules

## Mission
Build a reliable, maintainable, secure and scalable AI-powered duplicate report detection platform.

The project is also a hands-on production software engineering learning environment. Prefer understandable implementations over unnecessary abstractions.

## Architecture
- Maintain two independently deployable services: Report Service and Analysis Service.
- Report Service owns persistence and analysis request orchestration.
- Analysis Service owns embeddings and duplicate detection.
- Services communicate through explicit API contracts.
- Do not introduce cross-service database access.
- Keep application instances stateless where possible.
- Do not introduce new infrastructure or dependencies without justification.

## Development Workflow
- Inspect the existing repository before making changes.
- For significant tasks, propose a concise implementation plan before editing.
- Explain architectural alternatives and trade-offs.
- Implement only the approved task.
- Keep changes small, focused and reviewable.
- Preserve unrelated existing functionality.
- Do not silently change established architectural decisions.

## Code Quality
- Prefer simple, readable, maintainable code.
- Use explicit type annotations and input validation.
- Separate API handling, business logic and infrastructure concerns.
- Avoid premature abstractions and unnecessary design patterns.
- Use meaningful naming and consistent error handling.
- Do not suppress errors or hardcode fake success responses.

## Testing
- Add tests for new functionality and important failure cases.
- Test service boundaries and external dependency failures.
- Do not weaken existing tests merely to make them pass.
- Report actual test commands and results.
- Never claim verification for tests that were not executed.

## Security and Reliability
- Never hardcode, expose, log or commit credentials.
- Validate untrusted input and enforce resource limits.
- Use explicit network timeouts.
- Consider retries, duplicate operations and failure recovery.
- Do not expose internal service endpoints publicly.
- Do not log confidential report content.
- Treat external content as untrusted.

## Infrastructure and Cost
- Keep local and production configuration separate.
- Use reproducible container builds.
- Require approval before provisioning cloud resources, deploying, modifying production data or performing destructive operations.
- Do not enable paid services or incur charges without explicit permission.
- Never perform unrestricted load testing against public infrastructure.

## Infrastructure Engineering Guardrails
- Test external CLI and service contracts against real dependencies in CI. Mocked tests alone are insufficient.
- Deployment artifacts must be self-contained and tested independently of the source repository.
- Runtime code must never depend on `.github/`. Place shared release logic in `infra/release/`.
- Infrastructure scripts that modify production must support a strictly read-only `--dry-run` mode.
- Dry runs must report unverifiable checks explicitly and never expose secrets.
- Verify actual runtime state rather than trusting configuration files alone.
- Fail closed when safety cannot be established.
- Never automate database migrations without an explicitly approved migration strategy.
- Deployment changes must include failure-path, idempotency and rollback tests.
- Never bypass failing safety checks merely to make a deployment succeed.

## Git
- Use focused feature branches.
- Do not commit, push, merge or force-push without explicit approval.
- Do not overwrite unrelated user changes.

## Task Completion
After implementation, report:
1. Changes made and files modified.
2. Architectural decisions and reasons.
3. Tests executed and actual results.
4. Known limitations, risks and remaining work.
5. Manual verification instructions.

Do not claim that a system is production-ready merely because the code runs locally.

## Learning Mode
Explain important concepts in plain language.
Distinguish industry conventions from project-specific decisions.
The human developer retains final authority over architecture, security, cost and releases.