# Setting up free code signing with SignPath Foundation

The release workflow already builds `FrameMedic.exe` on GitHub and is ready to sign it. It signs
as soon as the secret and variables below exist. Until then it publishes unsigned builds.

## 1. Turn on two-factor authentication on GitHub

GitHub: *Settings > Password and authentication > Two-factor authentication*. SignPath requires it
for everyone who can change the repository.

## 2. Apply

Apply at https://signpath.org (Apply / Open-source projects) with:

- **Project:** FrameMedic
- **Repository:** https://github.com/Featherwolf/FrameMedic
- **License:** MIT (OSI-approved)
- **Build system:** GitHub Actions, `.github/workflows/release.yml`, GitHub-hosted runners
- **Code signing policy:** `CODE_SIGNING_POLICY.md` in the repository

SignPath reviews the project. That can take a while.

## 3. After approval, in SignPath

- Note your **organization ID**.
- Check the project slug (the workflow assumes `FrameMedic`) and the signing policy slug (the
  workflow assumes `release-signing`).
- Connect GitHub as the *trusted build system* for the project.
- Make sure the artifact configuration signs the Windows executable inside the uploaded artifact.
  GitHub artifacts arrive as a zip. The workflow sends two signing requests per release:
  1. one containing `FrameMedic.exe`
  2. one containing `FrameMedic-Setup.exe` (the installer, which bundles the already-signed app)

  An artifact configuration that signs any `.exe` in the zip covers both.
- Create an **API token** for a CI user that may submit signing requests.

## 4. In the GitHub repository

*Settings > Secrets and variables > Actions*:

- **Secret** `SIGNPATH_API_TOKEN`: the API token.
- **Variable** `SIGNPATH_ORGANIZATION_ID`: the organization ID.
- **Variables** `SIGNPATH_PROJECT_SLUG` and `SIGNPATH_POLICY_SLUG`: only if yours differ from
  `FrameMedic` / `release-signing`.

## 5. Release

Push a version tag, for example `git tag -a v0.1.5 -m "FrameMedic 0.1.5"` then
`git push origin v0.1.5`. The workflow then:

1. builds and tests the exe
2. sends it to SignPath and waits for the signing request to be approved
3. publishes the signed exe and its checksum on the release page

Finally, update the notice in `README.md` and `CODE_SIGNING_POLICY.md` to say releases are signed.
