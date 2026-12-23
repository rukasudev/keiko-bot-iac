# keiko-bot-iac

Infrastructure as code for the Keiko VPS.

The VPS is a small Hostinger box that runs the Keiko Discord bot, its API behind nginx, a
Prometheus stack, a self-hosted GitHub Actions runner and a TeamSpeak server.

This repository is public, so it says how the box is set up and not what state it is in.
The address, the login, the installed versions and every secret live in `vault.yml`, which
stays out of git.

## Why Ansible and not Terraform

Terraform manages resources that live behind an API. Almost nothing on this VPS does, and
what v1 adds around it is small (`docs/v1.md`, "Why no Terraform"):

| Layer | Managed by |
|---|---|
| The VPS itself | Hostinger hPanel, by hand — it is created once and never changes |
| Firewall / port allowlist | Hostinger hPanel, by hand — **not exposed by any API or provider** |
| DNS records | `playbooks/dns.yml` (Cloudflare) |
| Everything inside the box | `playbooks/site.yml` |
| The bot container | `release.yml` of keiko-bot, on each release |
| SSM parameters, R2 buckets, Grafana | `ssm-*.yml`, `r2.yml`, `grafana.yml` |

The Hostinger Terraform provider is community-maintained and only offers `hostinger_vps`,
`hostinger_vps_ssh_key`, `hostinger_vps_post_install_script` and `hostinger_dns_record` —
none of which cover the firewall, and importing the running VPS risks a recreate on any
attribute change. The previous contents of this repo (an AWS VPC, three subnets and a
security group in `sa-east-1`) described infrastructure the bot never used; they are kept
for reference under `legacy/aws-terraform/`.

## Layout

```
inventory/hosts.yml                   the VPS
inventory/group_vars/all/main.yml     all tunables (ports, domains, SSM names, buckets)
inventory/group_vars/all/vault.yml    secrets, login and versions, encrypted and out of git (see vault.yml.example)
playbooks/site.yml                    converge the whole box, or one role with --tags
playbooks/ssm-check.yml               which parameters of the bot are missing in SSM
playbooks/ssm-write.yml               create them from the vault
playbooks/r2.yml                      the R2 buckets, their retention and the backup lock
playbooks/grafana.yml                 the launch dashboard and alert rules of keiko-bot
playbooks/dns.yml                     Cloudflare records
roles/base                            packages, cron prunes, the cloud-init DNS fix
roles/docker                          Docker Engine, compose plugin, log rotation
roles/nginx                           the api.keikobot.com vhost, certbot and how long its logs stay
roles/monitoring                      prometheus + node_exporter
roles/teamspeak                       the TeamSpeak container
roles/github_runner                   the self-hosted Actions runner service
roles/keiko_bot                       checks the container release.yml of keiko-bot creates
tests/                                the playbooks against fake APIs, on this machine
```

`docs/v1.md` says what the v1 release needs from here, in which order, and what stays manual.

## Usage

```bash
ansible-galaxy collection install -r requirements.yml
cp inventory/group_vars/all/vault.yml.example inventory/group_vars/all/vault.yml   # fill it in
ansible-vault encrypt inventory/group_vars/all/vault.yml

ansible-playbook playbooks/site.yml --ask-vault-pass --check --diff    # dry run, always first
ansible-playbook playbooks/site.yml --ask-vault-pass

python3 tests/test_playbooks.py                                        # nothing leaves the machine
```

`ssm-write.yml` needs `boto3` and the password of `/metrics` needs `passlib`, both in the
Python that runs Ansible. `ssm-check.yml` needs the AWS CLI.

## Known gaps

- The firewall stays manual, in hPanel → VPS → Firewall.
- Registering the GitHub Actions runner needs a one-time token, so it stays a manual step.
  The playbook only keeps the service running.
- DNS still delegates to GoDaddy. `playbooks/dns.yml` writes the records for the switch in
  `docs/dns-migration.md`, which nothing here does.
- `site.yml` has never run against the VPS.
