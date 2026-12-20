# Sandbox reproducibility verification

Add `fixmem repro` to verify that removed cache paths can be regenerated:

- copy the project into an isolated sandbox (skipping VCS/fixmem state);
- remove selected relative paths only in the sandbox;
- run the supplied command and check which paths were recreated;
- leave the original project untouched and optionally keep the sandbox.
