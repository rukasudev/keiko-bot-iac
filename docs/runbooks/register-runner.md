# Registering the self-hosted GitHub Actions runner

The runner cannot be fully automated: registration needs a short-lived token that GitHub
only issues on demand. `roles/github_runner` therefore just keeps the service running and
fails with a pointer here if the runner was never registered.

## Steps

1. Get a registration token — it expires in an hour:

   ```bash
   gh api -X POST repos/rukasudev/keiko-bot/actions/runners/registration-token \
     --jq '.token'
   ```

2. On the VPS:

   ```bash
   cd <github_runner_dir>
   ./config.sh --url https://github.com/rukasudev/keiko-bot \
               --token <TOKEN> \
               --name <vps_name> \
               --labels self-hosted,Linux,X64 \
               --unattended
   ./svc.sh install
   ./svc.sh start
   ```

3. Re-run `ansible-playbook playbooks/site.yml` — the role will now find `.runner` and
   just enforce that the service is enabled.

## Notes

The unit name encodes the repo and hostname, so if either changes, update
`github_runner_service` in `inventory/group_vars/all/main.yml`.

The deploy job in `.github/workflows/release.yml` targets `runs-on: self-hosted`, so if the
runner is offline, deploys queue instead of failing — check the runner before debugging a
"stuck" deploy.
