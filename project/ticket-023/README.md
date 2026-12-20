# Sandbox reproducibility verification

- **Status**: DONE

Historical integration recorded during native adoption. GitHub PR #21, integrated commit `617e311ce7095c59c3bdb62a1e72e885801c7a62`.


Add `fixmem repro` to verify that removed cache paths can be regenerated:

- copy the project into an isolated sandbox (skipping VCS/fixmem state);
- remove selected relative paths only in the sandbox;
- run the supplied command and check which paths were recreated;
- leave the original project untouched and optionally keep the sandbox.
