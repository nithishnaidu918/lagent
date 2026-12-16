# Submission checklist — Langent

The assignment deadline is **18 December 2026, 2:00 PM IST**.

## Before submission

1. Extract the complete source ZIP (or use the existing local `C:\Users\choda\langent` folder). Run the setup and startup instructions in the root README.
2. Run the 20 automated tests. They are offline and require no cloud key.
3. Start Ollama and run `python -m scripts.live_smoke` in real-model mode; then open localhost:8765 and personally verify contextual response, interruption, reminders and memory. The build-environment model smoke test timed out because TCP was inaccessible; record an additional live demo if possible. Update documentation with actual observations, not invented results.
4. Review [technical documentation](TECHNICAL_DOCUMENTATION.md) and know how the revision/transaction/idempotency mechanisms work. Explain the implementation with your own understanding.

## Publish on GitHub

The user-provided destination is **[nithishnaidu918/lagent](https://github.com/nithishnaidu918/lagent)** (the repository spelling is `lagent`). GitHub network access was unavailable in the build environment, so the push is not verified. Do not send the repository URL as a completed submission until its files and accessibility are confirmed.

If the remote repository is empty, from the extracted source root in your own PowerShell terminal:

```powershell
git init -b main
git add README.md requirements.txt run.ps1 .gitignore langent tests scripts docs
git commit -m "Build revision-safe conversational AI prototype"
git remote add origin https://github.com/nithishnaidu918/lagent.git
git push -u origin main
```

The commands assume a new local Git repository and an empty remote. If the remote contains existing commits, clone it into a separate folder, inspect its history/files, copy or merge the project source into that clone, and commit/push to its current default branch without force-pushing or deleting existing work. If Git reports that a remote already exists, inspect it before changing anything. Do not include a local database, secrets, virtual environment, or `dist/`. Check that GitHub shows the README, source directories, architecture image, technical documentation, testing report and demo MP4. Verify access in a signed-out browser.

If the repository is successfully published at the intended name, the expected links are:

- Repository: `https://github.com/nithishnaidu918/lagent`
- Technical documentation: `https://github.com/nithishnaidu918/lagent/blob/main/docs/TECHNICAL_DOCUMENTATION.md`
- Architecture diagram: `https://github.com/nithishnaidu918/lagent/blob/main/docs/architecture.png`
- Testing report: `https://github.com/nithishnaidu918/lagent/blob/main/docs/TESTING_REPORT.md`
- Demo video: `https://github.com/nithishnaidu918/lagent/raw/refs/heads/main/docs/Langent_Demo.mp4`

These URLs assume the main branch; use the repository's actual default branch after publication and verify all links.

## Assignment email reply (draft)

Hello,

Please find my Langent conversational AI assignment submission below:

- GitHub repository: [verified repository link]
- Architecture diagram: [verified architecture link]
- Technical documentation: [verified documentation link]
- Testing report: [verified report link]
- Demo video: [verified video link]

The prototype implements revision-safe interruption handling, transactional reminder actions, conversation and persistent memory, and configurable hybrid model routing. Instructions to run the prototype and test suite are in the README. The testing report distinguishes deterministic/in-process verification from actual inference verification.

Thank you,  
Nithish
