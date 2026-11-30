# Setting up a factory host

This guide sets up the software factory of the [design](DESIGN.md) on a Linux host of your own: the
dispatcher, which polls GitHub and publishes as the factory's bot, and the runner, which runs a
coding agent in a rootless container. It describes no real machine. A value that belongs to your
host is written as a placeholder in angle brackets, such as `<runner-uid>`; replace each one.

The guide uses the names below. Any other names work, as long as they are used everywhere.

| Name | What it is |
| --- | --- |
| `factory-dispatcher` | The user that runs the dispatcher. It holds the GitHub App's private key. |
| `factory-runner` | The user that runs the runner and the agent's containers. It holds the Claude token. |
| `factory` | The group both users are in. It shares the checkout, the spool and the mirror. |
| `/srv/factory/app` | The checkout of `main` that both programs run from. |
| `/srv/factory/spool` | The spool, where the two programs exchange job and run files. |
| `/srv/factory/mirror` | The dispatcher's mirror of the repository, which the runner clones from. |

Commands marked **as root** need root. Commands marked **as the dispatcher** or **as the runner**
run in a shell of that user that has the user's own systemd manager and runtime directory, which
`systemctl --user` and rootless Podman need. `sudo machinectl shell factory-runner@` opens such a
shell (`machinectl` comes in the `systemd-container` package on Debian and Ubuntu). A shell opened
with `sudo -u factory-runner -H bash` works too, once `export XDG_RUNTIME_DIR=/run/user/$(id -u)`
is typed in it; that directory exists once lingering is on (section 2).

## What is built and what is not

The ad-hoc pipeline runs end to end: a trusted person labels an issue `factory:fix`, and the factory
answers with a draft pull request from its bot, or with questions on the issue. Hosted workflows
then check each pull request and review it with a second model; the factory fixes what fails, for
up to three rounds, hands the pull request to a person when everything passes, and answers that
person's review (section 9).

The epic pipeline is built and running: a trusted person labels an issue `factory:epic`, and
the factory carries it through a design pull request, a plan pull request, one step issue and one
pull request per step of the plan, and a summary (section 9, "Epics"). Its first live run was a
rehearsal on one small epic, recorded in
[the plan of build step 4](plans/04-epic-pipeline.md#from-the-rehearsal).

These parts of the design are not built yet:

- service containers: a run for an app that declares services is refused;
- a notice for a pull request whose checks stay pending for good, such as after a cancelled
  workflow run: the pull request's own page shows it;
- runs in parallel: one job runs at a time.

## 1. What the host needs

- Linux with systemd (user managers and lingering), cgroup v2 and nftables. Design section 12
  lists the requirements and the rules for a host that is shared with other software.
- Outbound access to the internet. No inbound port is opened: the factory only connects out.
- Python 3.11 or newer as `/usr/bin/python3`, git 2.39 or newer, and the `openssl` command, which
  signs the GitHub App's tokens.
- Rootless Podman 4.3 or newer, which the runner needs for `--userns=keep-id:uid=<n>,gid=<n>`, with
  `slirp4netns` for the agent's network and the `newuidmap` and `newgidmap` helpers (the `uidmap`
  package on Debian and Ubuntu).
- Memory and processor time to spare: agent runs build and test real apps (section 4).

The host needs neither Node.js nor Claude Code: the agent image brings both, and also `tini`,
which runs as the first process of each container. None of the three is installed on the host.

## 2. Users, group and directories

As root:

```sh
groupadd factory
useradd --create-home --shell /bin/bash --groups factory factory-dispatcher
useradd --create-home --shell /bin/bash --groups factory factory-runner
install -d -o root -g factory -m 0750 /srv/factory
install -d -o factory-dispatcher -g factory -m 2750 /srv/factory/app /srv/factory/spool /srv/factory/mirror
loginctl enable-linger factory-dispatcher factory-runner
grep factory-runner /etc/subuid /etc/subgid
```

Create both as ordinary users, not system users. An ordinary user gets a journal of its own and
subordinate user and group ids, which rootless Podman needs; the last command shows them. If it
prints nothing, give the runner a range with `usermod --add-subuids <first>-<last> --add-subgids
<first>-<last> factory-runner`. Lingering starts each user's systemd manager at boot, so the
services run while nobody is logged in.

| Path | Owner, group | Mode | Holds |
| --- | --- | --- | --- |
| `/srv/factory` | `root`, `factory` | `0750` | The three directories below. |
| `/srv/factory/app` | `factory-dispatcher`, `factory` | `2750` | The checkout of `main`. |
| `/srv/factory/spool` | `factory-dispatcher`, `factory` | `2750` | `jobs/` and `runs/`. |
| `/srv/factory/spool/jobs` | `factory-dispatcher`, `factory` | `2750` | A directory per job, written by the dispatcher. |
| `/srv/factory/spool/runs` | `factory-dispatcher`, `factory` | `2770` | A directory per run, which the runner creates. |
| `/srv/factory/mirror` | `factory-dispatcher`, `factory` | `2750` | `repo.git`, the mirror. |
| `~/.config/factory` of each user | the user | `0700` | The user's environment files, and the App's key or the Claude token. |
| `~/.local/state/factory` of the dispatcher | `factory-dispatcher` | `0700` | `work.git`, where bundles are checked, and scratch files. |
| `~/.local/state/factory` of the runner | `factory-runner` | `0700` | The runner's lock, the job workspaces and the transcripts. |

The spool's root belongs to the dispatcher, and the runner cannot write in it. The dispatcher
creates `jobs/` and `runs/` when it starts, so it starts first; the runner only checks that
`runs/` exists. `runs/` is group-writable so that the runner can add a directory for each run. The
set-group-id bit (the `2` in `2750`) gives everything created below the group `factory`, and the
services' `UMask=0027` keeps it readable for the group and closed to everyone else. The dispatcher
would create a missing mirror directory as private, so it is created here, where the runner can
read it. Each program creates its own state directory when it starts.

Two runners must never share a spool: the lock that keeps a second runner out covers one work
directory, and a second runner on the same spool would hand a job to two agents.

Rootless Podman uses the slow `vfs` storage driver unless told otherwise. On Linux 5.13 or newer,
switch the runner to native overlay before the first image is built. As the runner:

```sh
mkdir -p ~/.config/containers
printf '[storage]\ndriver = "overlay"\n' > ~/.config/containers/storage.conf
podman info --format '{{.Store.GraphDriverName}}'
```

The last command prints `overlay`.

## 3. Firewall for the runner user

The runner user and its containers may reach the public internet and nothing on the host or its
networks. One nftables table of its own holds the rules. Its `output` chain sends every packet that
a process of the runner user sends to a second chain, which:

1. accepts the packets of connections that are already established;
2. accepts DNS (port 53, UDP and TCP) to the host's resolvers, which may sit on the loopback
   interface or on a private network, so this comes before the rejections;
3. rejects packets to the loopback interface, so that no service on the host's loopback can be
   reached;
4. rejects packets to every address of the host itself;
5. rejects packets to the private and link-local ranges: the three private IPv4 ranges of RFC
   1918, the carrier-grade NAT range of RFC 6598, the IPv4 link-local range, and the IPv6
   unique-local and link-local ranges.

The agent's containers reach the network through `slirp4netns`, a process of the runner user, so
the same rules hold for them. Inside a container the agent has a loopback of its own, which these
rules do not touch. Other users are not affected.

Where another tool, such as Docker, keeps packet-filter rules of its own, the factory must leave
them alone. The file below replaces only its own table, and a unit of its own loads it. Do not
load it through the distribution's `nftables.service`: that service's stock configuration starts
with `flush ruleset`, which removes every other tool's rules.

As root, create the directory with `install -d -m 0755 /etc/factory`, write
`/etc/factory/runner-firewall.nft` as below, and replace the placeholders. `id -u factory-runner`
prints the runner's user id. Write each range in CIDR notation, as its RFC gives
it. The resolvers are the addresses in `/etc/resolv.conf`, and where systemd-resolved runs, also
the servers that `resolvectl status` lists. When the host has no IPv6 resolver, delete the
`RESOLVERS_V6` line and the two rules that use it.

```nft
define RUNNER_UID = <runner-uid>
define RESOLVERS_V4 = { <resolver-ipv4-addresses> }
define RESOLVERS_V6 = { <resolver-ipv6-addresses> }
define PRIVATE_V4 = { <rfc-1918-ranges>, <rfc-6598-range>, <ipv4-link-local-range> }
define PRIVATE_V6 = { <ipv6-unique-local-range>, <ipv6-link-local-range> }

# Replace this table, and only this table, each time the file is loaded.
table inet factory_runner
delete table inet factory_runner

table inet factory_runner {
    chain output {
        type filter hook output priority filter; policy accept;
        meta skuid $RUNNER_UID jump runner
    }

    chain runner {
        ct state established,related accept
        ip daddr $RESOLVERS_V4 udp dport 53 accept
        ip daddr $RESOLVERS_V4 tcp dport 53 accept
        ip6 daddr $RESOLVERS_V6 udp dport 53 accept
        ip6 daddr $RESOLVERS_V6 tcp dport 53 accept
        oifname "lo" reject
        fib daddr type local reject
        ip daddr $PRIVATE_V4 reject
        ip6 daddr $PRIVATE_V6 reject
    }
}
```

As root, write `/etc/systemd/system/factory-runner-firewall.service`:

```ini
[Unit]
Description=Firewall table for the software factory's runner user
DefaultDependencies=no
Wants=network-pre.target
Before=network-pre.target shutdown.target
Conflicts=shutdown.target

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/sbin/nft -f /etc/factory/runner-firewall.nft
ExecReload=/usr/sbin/nft -f /etc/factory/runner-firewall.nft
ExecStop=/usr/sbin/nft delete table inet factory_runner

[Install]
WantedBy=sysinit.target
```

Then load it and look at what is loaded:

```sh
systemctl daemon-reload
systemctl enable --now factory-runner-firewall.service
nft list table inet factory_runner
```

**The check that proves it.** The runner checks its own confinement: `python3 -m factory.runner
--check` (section 7, step 6) prints `confinement: ok` when the host refuses it a connection to its
own listener on the loopback address. The runner makes the same probe before every job, and
refuses the job when the connection succeeds. Check it by hand as well, with checks that change
nothing. As the dispatcher, start a listener in an empty directory; it listens on every address of
the host for the moment of the check:

```sh
cd "$(mktemp -d)" && python3 -m http.server 8765
```

As the runner, in another shell:

```sh
curl -sS --max-time 5 http://localhost:8765/; echo "exit $?"
curl -sS --max-time 5 http://<an-address-of-this-host>:8765/; echo "exit $?"
curl -sS --max-time 10 -o /dev/null -w '%{http_code}\n' https://api.github.com/
```

The first two fail (curl cannot connect, exit 7), and the third prints `200`. The same two `curl`
commands run as the dispatcher print the empty directory's listing. Stop the listener with Ctrl-C.

## 4. Resource cap

Agent runs build and test real apps, so they get a fixed budget. It is a setting on the runner
user's slice, enforced by systemd for every process of the user, the containers included. As
root, with the budget your host can spare:

```sh
install -d /etc/systemd/system/user-<runner-uid>.slice.d
cat > /etc/systemd/system/user-<runner-uid>.slice.d/50-factory.conf <<'EOF'
[Slice]
MemoryMax=<memory-budget>
CPUQuota=<cpu-budget>
TasksMax=<task-limit>
CPUWeight=20
IOWeight=20
EOF
systemctl daemon-reload
systemctl show user-<runner-uid>.slice -p MemoryMax -p CPUQuotaPerSecUSec -p TasksMax -p CPUWeight
```

`MemoryMax` takes a size such as `6G`; when the runner's processes need more, the kernel ends one
of them, and nothing outside the slice. `CPUQuota` takes a share of one core, such as `300%` for
three cores. `TasksMax` takes a number of processes and threads, such as `2048`. `CPUWeight` and
`IOWeight` give the runner a smaller share than other users' processes when the host is busy.

The quota caps the time the runner's processes get, but a container still sees every CPU of the
host, and a test runner inside starts one worker per CPU it sees: under a quota of four cores on a
host with sixteen, the workers get too little time and the app's tests time out. So the runner
keeps itself, and every container it starts, to as many CPUs as `cpus` under `[agent]` in
`factory/config.toml` names, `cpus = 4` as shipped, and to all of them on a host with fewer. Make
the two agree: `CPUQuota=400%` for `cpus = 4`. A change to `cpus` is a commit to `main`, like any
change to that file.

The slice caps no disk. A run writes its checkout, its dependencies and its container's files
on the runner's disk: the checkout in the work directory (`FACTORY_WORK_DIR`), the rest in the
runner's container storage, `~/.local/share/containers`. Put both on a file system of a fixed
size, such as a partition or a mounted image file of their own, or put the runner user under a
disk quota, so that a run that fills its disk stops the factory's runs and nothing else on the
host. The runner keeps at most 200 MB of a run's transcript and 10 MB of its error output, and
reads the rest without keeping it. A runner that starts on a full disk first removes what earlier
runs left, and then records them.

## 5. The GitHub App

The App gives the factory its own identity: its pull requests, comments and commits show as
`<app-slug>[bot]`, so the owner can approve them. In the GitHub account that owns the repository:

1. Open Settings, Developer settings, GitHub Apps, and choose New GitHub App.
2. Give it a name; GitHub turns it into the App's slug, as in `https://github.com/apps/<app-slug>`.
   Set the homepage URL to the repository's. Under Webhook, clear Active: the factory polls, and
   nothing connects in.
3. Set the repository permissions exactly as design section 8 lists them, and leave every other
   permission at No access (GitHub adds read access to Metadata itself):

   | Permission | Access |
   | --- | --- |
   | Contents | Read and write |
   | Pull requests | Read and write |
   | Issues | Read and write |
   | Checks, Commit statuses, Actions | Read-only |
   | Workflows, Administration | No access |

4. Under "Where can this GitHub App be installed?", choose "Only on this account", and create it.
5. The App's page shows its App ID: that is `FACTORY_APP_ID`.
6. Under Private keys, generate a private key. The browser downloads a `.pem` file. Copy it to the
   host into a directory that only its owner can read, such as one made with `mkdir -m 0700`, and
   never into a shared one such as `/tmp`. Then, as root, install it where only the dispatcher can
   read it, and delete the copy, on the host and where it was downloaded:

   ```sh
   install -d -o factory-dispatcher -m 0700 ~factory-dispatcher/.config ~factory-dispatcher/.config/factory
   install -o factory-dispatcher -m 0600 <downloaded-key-file> ~factory-dispatcher/.config/factory/app.pem
   rm <downloaded-key-file>
   ```

   Its absolute path is `FACTORY_APP_KEY_FILE`.
7. Install the App on the repository: Install App, "Only select repositories", the repository.
   The installation's page ends in its id, as in `https://github.com/settings/installations/<id>`:
   that is `FACTORY_INSTALLATION_ID`.
8. `FACTORY_BOT_LOGIN` is `<app-slug>[bot]`. `FACTORY_BOT_USER_ID` is the bot's numeric user id,
   which is not the App ID; this prints it:

   ```sh
   curl -s 'https://api.github.com/users/<app-slug>%5Bbot%5D' | python3 -c 'import json, sys; print(json.load(sys.stdin)["id"])'
   ```

   The bot's commits carry the email `<bot-user-id>+<app-slug>[bot]@users.noreply.github.com`,
   which the dispatcher derives from these two values.

Three things in the repository belong with the App:

- `trusted_logins` in `factory/config.toml` lists the GitHub logins whose labels and comments
  count. In a fork, set it to your own login with a commit to `main` before you deploy.
- The labels come from `factory/config.toml`. `python3 -m factory.labels` lists the ones GitHub
  lacks or holds differently, and `python3 -m factory.labels --apply` creates and updates them. Run
  it from a checkout on a machine where `gh` is signed in as a maintainer, not on the host, which
  holds no maintainer's credentials.
- The rulesets and Actions settings of design section 8: GitHub refuses a force push to a
  `factory/` branch and a push to `main` whatever the factory's own code does.

The second-model review runs on GitHub, not on the host (design section 11). In the repository's
settings, under Secrets and variables, Actions:

| Name | Kind | Value |
| --- | --- | --- |
| `OPENAI_API_KEY` | Repository secret | An OpenAI API key that may call the Responses API with the review model. Without it the review cannot run: its check passes, and its comment says so. |
| `FACTORY_REVIEW_MODEL` | Repository variable, optional | The model that is asked first. Empty or unset: `gpt-6.2-astra`. |
| `FACTORY_REVIEW_FALLBACK_MODEL` | Repository variable, optional | The model that is asked when the first gives no answer. Empty or unset: `gpt-6.2-sol`. |
| `FACTORY_REVIEW_EFFORT` | Repository variable, optional | The reasoning effort of the request. Empty or unset: `high`. |

A review is usually one request to the provider's Responses API that holds the change and its
context (design section 11), and costs the provider's price for that many tokens. It can be more
than one: a request is sent once more after a server error, and again to the fallback model when
the first gives no answer, and the provider may count the tokens of an attempt that failed. A plan
step of this repository's first epic is about 145,000 characters of material; the first review,
of the pull request that made this change, sent 381,000 characters, which the provider counted as
100,000 input tokens and answered in two minutes. The review's comment names
the model that answered, or the first model when none did; it says `unknown` when the job ended
before the request could name one, which is the case in the first two points below. When a review
could not run, the Review workflow's run says why. Look in this order:

1. A step of the `ask` job that ended with an error before any request: the head commit could not
   be fetched, or a variable holds a value the request refuses, which the step's log names.
2. In the log of the step that asks, the line "nothing is asked": the base commit does not hold
   the request yet, which is so only for the pull request that adds it.
3. In the same log, a line `<model> gave no answer:` for each model that was asked: with the
   provider's own code and message when the request failed, or with what was wrong with the
   answer when it was not of the form asked for or too large to pass on. A line that starts with
   `no answer:` with no such line before it means that nothing was sent, for example because the
   change is too large.
4. A warning on the `ask` job that an answer was too large to pass on, which is a last guard
   behind the same check in the request.

An answer that reaches the `review` job is cut until it fits one comment, findings from the end if
it must be, so the size of a comment is not a reason of its own.

The `ask` log also says how many characters were sent and how many tokens the provider counted for
each response it completed; a request that failed outright has no count.

The key must belong to an organisation the provider lets call the Responses API. The monthly API
credits of a ChatGPT subscription pay for such calls; they do not pay for the provider's Codex
action, which is why the review does not use it.

## 6. The Claude token

The runner signs the agent in with a long-lived token of the Claude subscription, which
`claude setup-token` makes after a sign-in in the browser. Run it on any machine where Claude Code
is installed, or, once the image is built (section 7, step 5), in the image as the runner:

```sh
podman run --rm -it --pull=never localhost/factory-agent claude setup-token
```

Store the token as the runner. Type these lines in the runner's own shell:

```sh
mkdir -p -m 0700 ~/.config/factory
umask 077
read -r -s -p 'Token: ' token
printf 'CLAUDE_CODE_OAUTH_TOKEN=%s\n' "$token" > ~/.config/factory/claude.env
unset token
chmod 600 ~/.config/factory/claude.env
```

`read -s` keeps the token off the screen and out of the shell's history, and `printf` is built
into the shell, so the token never appears in a list of processes. Do not wrap these lines in
`sudo -i -u factory-runner bash -c '...'`: with `-i`, the outer shell expands `$token` before
`read` sets it, and the file gets an empty value. To check the file without showing the token,
`wc -c ~/.config/factory/claude.env` prints its length, and `stat -c '%a %U'
~/.config/factory/claude.env` prints `600 factory-runner`. The token expires about a year after it
was made; then make a new one, replace the file, and restart the runner.

## 7. Deploying

1. **The checkout.** As the dispatcher:

   ```sh
   umask 0027
   git clone https://github.com/<owner>/<repository>.git /srv/factory/app
   ```

2. **The environment files.** As the dispatcher, then as the runner, copy the user's example and
   fill it in:

   ```sh
   mkdir -p -m 0700 ~/.config/factory
   install -m 0600 /srv/factory/app/factory/deploy/dispatcher.env.example ~/.config/factory/dispatcher.env
   ```

   The runner copies `runner.env.example` to `~/.config/factory/runner.env` the same way. Its
   `claude.env` (section 6) has to exist before the check in step 6.

   | Variable | File | Value |
   | --- | --- | --- |
   | `FACTORY_REPOSITORY` | `dispatcher.env` | The repository as `<owner>/<repository>`. |
   | `FACTORY_APP_ID` | `dispatcher.env` | The App ID (section 5, step 5). |
   | `FACTORY_INSTALLATION_ID` | `dispatcher.env` | The installation's id (section 5, step 7). |
   | `FACTORY_APP_KEY_FILE` | `dispatcher.env` | The absolute path of the App's key (section 5, step 6). |
   | `FACTORY_BOT_LOGIN` | `dispatcher.env` | `<app-slug>[bot]`. |
   | `FACTORY_BOT_USER_ID` | `dispatcher.env` | The bot's user id (section 5, step 8). |
   | `FACTORY_SPOOL_DIR` | both | `/srv/factory/spool`. |
   | `FACTORY_MIRROR_DIR` | both | `/srv/factory/mirror`. |
   | `FACTORY_STATE_DIR` | `dispatcher.env` | `<dispatcher-home>/.local/state/factory`. |
   | `FACTORY_WORK_DIR` | `runner.env` | `<runner-home>/.local/state/factory`. |
   | `FACTORY_IMAGE` | `runner.env` | The name the image is built under: `localhost/factory-agent`. |
   | `CLAUDE_CODE_OAUTH_TOKEN` | `claude.env` | The Claude token (section 6). |

   systemd does not expand `~` or `%h` inside these files, so every directory is written out as an
   absolute path. The runner's directories may not contain a colon or a comma. Both systemd and
   the shell read the files, so each value stays plain: no quotes, no spaces, and comments on
   lines of their own. A program that finds a variable missing or malformed exits with status 2
   and names the variable, never its value.

3. **A dry run.** As the dispatcher:

   ```sh
   cd /srv/factory/app
   (set -a && . ~/.config/factory/dispatcher.env && set +a && python3 -m factory.dispatcher --dry-run)
   ```

   It reads GitHub as the bot and prints one line for each action a poll would take, such as
   `issue #12: start a fix_issue run for app <app>`, and writes nothing anywhere. No output means
   there is nothing to do. A failure is logged with its kind: `AuthError` when `openssl` cannot
   sign with the key, `GitHubError` when GitHub refuses a request, for example for a wrong App ID
   or installation id. The parentheses keep the settings out of your shell.

4. **Start the dispatcher.** If labelled issues are open already, first add the `factory:halt`
   label to any open issue, so that no run starts before the runner is ready. As the dispatcher:

   ```sh
   mkdir -p ~/.config/systemd/user
   cp /srv/factory/app/factory/deploy/factory-dispatcher.service ~/.config/systemd/user/
   systemctl --user daemon-reload
   systemctl --user enable --now factory-dispatcher.service
   journalctl --user -u factory-dispatcher -n 20
   ls -ld /srv/factory/spool/jobs /srv/factory/spool/runs
   ```

   The last command shows `drwxr-s---` for `jobs` and `drwxrws---` for `runs`.

5. **Build the image.** As the runner:

   ```sh
   cd /srv/factory/app
   (set -a && . ~/.config/factory/runner.env && set +a && python3 -m factory.image.build)
   ```

   It builds `factory/image/Containerfile` with the base image and the Claude Code version that
   `factory/config.toml` names, and labels the image with a digest of the harness: the hooks, the
   Claude Code settings, the factory's modules and configuration, and the image's own files. The
   image installs the hooks as system-level settings that a file in a checkout cannot override,
   and the same settings fix `FACTORY_RUN`, `FACTORY_JOB_DIR` and `FACTORY_RESULT_PATH`, so no
   settings file the agent writes can change them. The hooks' commands name their interpreter and
   start it with `-E -s`, so that no `PYTHON` variable and no user site directory in the agent's
   home reaches a hook. The harness copy and the Claude Code CLI are owned by root. What the agent
   installs globally with npm goes to its own home directory, last on its `PATH`, so it shadows
   none of the system's commands. `tini` runs as the first process of each container and reaps
   the processes the agent's tools leave behind.
   `python3 -m factory.image.build --print-digest` prints the digest of the checkout, and before
   every job the runner compares the two. The build downloads from public registries, so it is
   also the first proof that the runner's containers resolve names and reach the internet under
   the firewall.

6. **Check.** As the runner:

   ```sh
   (set -a && . ~/.config/factory/runner.env && . ~/.config/factory/claude.env && set +a && python3 -m factory.runner --check)
   ```

   On a healthy host it prints these four lines and exits with status 0:

   ```text
   confinement: ok
   image: ok
   spool: ok
   cpus: 4
   ```

   Any other line among the first three names what to fix: the firewall (section 3), the image
   (step 5), or the spool, which exists once the dispatcher has started (step 4). The last line
   names the number of CPUs the runner's jobs use (section 4), and never fails the check. The check
   creates the work directory and a temporary file in it, limits no CPU and takes no lock.

7. **Start the runner.** As the runner:

   ```sh
   mkdir -p ~/.config/systemd/user
   cp /srv/factory/app/factory/deploy/factory-runner.service ~/.config/systemd/user/
   systemctl --user daemon-reload
   systemctl --user enable --now factory-runner.service
   journalctl --user -u factory-runner -n 20
   ```

   Then remove `factory:halt`, if you added it.

The runner holds an exclusive lock in its work directory, so one runner runs per host; a second
one exits with "another runner holds the lock on the work directory". The dispatcher holds one in
its state directory in the same way, also for `--once`, and a second one exits with "another
dispatcher holds the lock on the state directory"; `--dry-run` takes no lock. For another layout,
change `WorkingDirectory=` in both copied unit files and the directories in the environment files;
to use another Python, change `ExecStart=`.

## 8. Updating

1. Add `factory:halt` to any open issue. No new run starts, and finished runs are still published.
2. Wait until no run is going on and every job is closed. As the runner,
   `podman ps --format '{{.Names}}'` lists no name that starts with `factory-`. A run that is
   still going when the runner stops ends as **ended without a result** with the reason
   `internal`, and `/factory retry` runs it again. Stopped containers are not enough: a job that
   the old version left finished but not published has a request the new version refuses, so
   publishing it fails again and again, and the job holds every start. A job is closed when
   `closed.json` exists in its directory. As the dispatcher, this lists each job that has no
   `closed.json`:

   ```sh
   for job in /srv/factory/spool/jobs/*/; do [ -e "${job}closed.json" ] || echo "$job"; done
   ```

   Wait while the old dispatcher publishes those jobs and closes them. For a job that stays on
   the list, read its issue from the job's id ("Logs, transcripts and job files", below), then
   close the issue or remove its label (`factory:fix` or `factory:epic`). The old dispatcher
   closes the job on its next poll.
3. As the dispatcher, `umask 0027`, as in section 7, so that new files stay readable for the
   group and closed to everyone else, then `git -C /srv/factory/app pull --ff-only`. Then
   `git -C /srv/factory/app diff --stat ORIG_HEAD HEAD -- factory/deploy` shows whether a unit or
   an example file changed: copy a changed unit again (repeating any change made for another
   layout), and add any new variable to the environment file. To try the new version with one
   poll of `--once` (section 9), stop the dispatcher's service first with
   `systemctl --user stop factory-dispatcher.service`: the service holds the lock, and a second
   dispatcher exits.
4. As the runner, rebuild the image (section 7, step 5) and run the check (step 6). The runner
   refuses to work with an image that does not match the deployed harness: until the image is
   rebuilt, every job is refused with the reason `image`.
5. Restart both, each as its own user: `systemctl --user daemon-reload`, then
   `systemctl --user restart factory-dispatcher.service` as the dispatcher and
   `systemctl --user restart factory-runner.service` as the runner. Each program reads
   `factory/config.toml` when it starts.
6. Remove `factory:halt`.

The update that brings the hosted checks, the review, fix rounds, the hand-off and revise runs
(build step 3 of the design) adds no environment variable and no other host step: pull, rebuild
the image, and restart both. The review's secret and variables live on GitHub (section 5).

The update that brings the epic pipeline (build step 4 of the design) adds no environment
variable either, and no other host step: halt, pull, rebuild the image, restart both, and remove
the halt, as above. The image must be rebuilt, since its harness digest covers the factory's
modules and this update adds some. The dispatcher reads epic plans from the mirror it already
keeps. The labels the epic pipeline uses, `factory:epic`, `factory:step`, `status:design`,
`status:plan` and the `stage:` labels, were already in `factory/config.toml`: run
`python3 -m factory.labels` from a maintainer's checkout (section 5) to see that GitHub has each
of them, and create any it lists with `--apply`.

## 9. Operating

### Labels a person applies

| Label | Effect |
| --- | --- |
| `factory:fix` | The factory takes the issue: one small change, a bug fix, a small feature or a chore, as one pull request. It counts only when the person who applied it last is in `trusted_logins`. |
| `factory:epic` | The factory takes the issue as an epic: a design, a plan, then one pull request per step of the plan ("Epics", below). It counts only when the person who applied it last is in `trusted_logins`. An issue with both labels is an epic. |
| `factory:pause` | No new run starts for this issue, and on an epic none for its steps either; a run that is going on finishes and is published. It counts from anyone, since stopping is always safe. |
| `factory:halt` | On any open issue: no new run starts anywhere; runs that are going on finish and are published. It counts from anyone. |

Removing `factory:fix` or `factory:epic`, or closing the issue, drops a run that has not started,
and a run that ends afterwards is not published. For an epic this holds for the runs of its step
issues too.

### Labels the dispatcher applies

The dispatcher keeps at most one status label on each issue it handles.

| Label | Means |
| --- | --- |
| `status:queued` | The issue waits to start: another run is going on, the issue or its epic is paused, the factory is halted, or a usage limit holds. |
| `status:design` | An epic in its design phase: a design run is queued, going on or being published, or the design pull request is open, before and after the hand-off, until a person merges it. |
| `status:plan` | An epic in its plan phase, in the same way, until a person merges the plan pull request. |
| `status:building` | For a small change or a step issue: a run is queued, going on or being published, or its pull request is open, before and after the hand-off, until it is merged. For an epic: its steps are being built. |
| `status:needs-human` | The factory waits for a person: a question, a failure, a notice such as the one after the last fix round or one of an epic's notices, or a pull request closed without merging. |
| `status:done` | The issue's pull request is merged; for an epic, every step issue is closed and the summary is posted. |

A closed issue whose pull request was not merged loses its status label. A closed epic keeps
`status:done` and otherwise loses its status label. A step issue that has not started and is not
the next step carries no status label.

The dispatcher also applies these, and never removes them:

| Label | Means |
| --- | --- |
| `factory:step` | A step issue the factory created from a merged plan. Remove it to take the step over ("Epics", below). |
| `stage:fix`, `stage:design`, `stage:plan`, `stage:step` | What a pull request of the bot is for: a small change, an epic's design, its plan, or one of its steps. |

### Steering

Only comments and reviews by people in `trusted_logins` steer. Comments by anyone else are never
passed to the agent and start nothing. The comments of an issue and of its pull request form one
stream, so a reply or a command works on either.

| Signal from a trusted person | Effect |
| --- | --- |
| A comment after a question, or after a notice that asks for something | The next run starts, with the comment in its context, from the commits the last run left on the work branch. After a question from a fix or revise run, that stage starts again, a fix run at round 1. |
| `/factory retry` as the first line of a comment | After a run that **failed**, **timed out**, **ended without a result**, was **not started** or had its **work not published**, after the notice that the fix rounds are used up, or after the pull request was closed without merging: the run starts again from the work branch. After a fix or revise run, that stage starts again, a fix run at round 1. A fix run starts only while a check of the head fails: when the checks have passed since, the pull request is handed over without a run, and while they are running the factory waits for them. |
| A review of the pull request that requests changes or leaves comments | One revise run answers every such review that no revise run has answered yet, with one reply in each of their unresolved threads. A single comment on the diff counts, since GitHub records it as a review that comments. An approval starts nothing. |
| `/factory revise <instruction>` as the first line of a comment | One revise run. The instruction is the rest of that line and every line below the command, so you may write it on the lines below. The whole comment is in the run's context. It needs an open pull request. A command with no text and no review to answer makes the agent ask what should change. |
| A line `app: <name>` in a comment | The run works on the app in `apps/<name>`. The last such line counts, and a name that is no app gets the notice that asks for one. Without such a line, the App field of the issue form counts when the issue's author is trusted, and then, for a small change only, the only app, when there is one. An epic's design may name an app that does not exist yet ("Epics", below). |

A review or a `/factory revise` written while a run is going on is answered by the next revise run.
The factory tells what is still to answer by comparing each review's time on GitHub with the time
the newest revise job was created, by the host's clock. The host's clock must be kept synchronised
with network time. A host clock that runs behind GitHub's makes the review that started a revise
run count again until a later job's time passes the review's time. A host clock that runs ahead
can make a review written just after a revise run starts go unanswered. GitHub refuses the App's
token when the clocks differ by more than a few minutes, which bounds both.

The factory posts a notice on the issue and waits in four cases. When it cannot tell the app, it
asks for an `app:` line. When the issue's author is outside the trusted list, the agent is never
shown the issue's title or body, and a trusted person restates the request in a comment; the run
starts from that comment. When the pull request is closed without merging, `/factory retry` runs
again. When the fix rounds are used up, it says so (next section). An epic and its steps have
three new notices, and the notice for the app also comes for an epic's app ("Epics", below).

### Checks, fix rounds and the hand-off

After every run that ends **done** on an open pull request, the factory waits for three checks
on the pull request's head, the `required_checks` in `factory/config.toml`:

| Check | Workflow | Passes when |
| --- | --- | --- |
| `repository` | Repository checks | `scripts/check_repo.py` and the factory's tests pass. |
| `apps` | App checks | Each app the change touches passes its `setup` and `check` commands from its `factory.toml`, each app in a job of its own named `app (<app>)`, or the change touches no app. |
| `review` | Review | The second-model review found no blocker and no major finding, or could not run. It posts a comment with what it found, or that it could not run. |

Only check runs that GitHub Actions created count. The checks have failed when one of the three
ended as failed or timed out. They are pending while one of them is missing, queued, running,
cancelled, skipped or waiting for a person's approval (a run that needs approval is nothing an
agent can fix), and have passed when all three succeeded.

- **Failed.** A fix run starts on the pull request's branch. Its context holds the end of each
  failed job's log and, when the review failed, the review's findings. Its comment's first line
  names the round. A fix run that ends **done** is followed the same way, so fix runs follow each
  other until the checks pass, at most `max_fix_rounds` of them in a row
  (`max_fix_rounds = 3` in `factory/config.toml`). When the checks still fail after the last one,
  the factory posts this notice on the pull request and sets `status:needs-human` on the issue:

  > The automated fix runs did not make the checks pass, and the limit of fix rounds in a row is reached. Comment `/factory retry` to start again, or a person takes over the pull request.

  What a person does after this notice is in "Taking a pull request over", below.
- **Pending.** Nothing happens until they finish. A check that never finishes, such as one whose
  workflow run was cancelled, holds the pull request until a person reruns it on GitHub.
- **Passed.** The factory hands the pull request over. It marks the pull request ready for review
  when it is a draft, asks the person who labelled the issue for a review (for an epic's design,
  plan and steps, the person who labelled the epic), and posts one comment on the pull request.
  When the review passed, the comment reads:

  > The checks pass and the automated review found nothing blocking. The pull request is ready for a person's review.

  When the review could not run, or left no comment for the head, it reads:

  > The checks pass. The automated review gave no verdict for this commit, so no second model has read it. The pull request is ready for a person's review.

The hand-off happens once for each head, and the issue keeps its status until the pull request
merges: `status:building`, or for an epic `status:design` or `status:plan`. After it, the pull
request is a person's: a check that fails, for example after
a push of their own, starts no fix run. A review or `/factory revise` starts a revise run. A revise
run that ends **done** is followed like any finished run: fix runs when its checks fail, and a new
hand-off, with a new comment and review request, when they pass. A revise run that committed
nothing leaves the head as it was, and the same head is not handed over twice.

### Taking a pull request over

- **Pause and halt.** `factory:pause` and `factory:halt` hold back new runs only. The hand-off, the
  notices and the status labels go on: a pull request whose checks pass is handed over while its
  issue is paused or the factory is halted.
- **A commit you push.** Before the hand-off, a commit you push to the work branch is treated like
  any head. When its checks fail, a fix run starts on top of it, counted with the fix rounds
  before it. After the hand-off, failing checks start nothing, and only a review or
  `/factory revise` starts a run.
- **Stopping the factory for good.** To stop the factory acting on an issue and its pull request
  altogether, remove the `factory:fix` label from the issue. The factory then starts nothing,
  hands nothing over and posts nothing for it, drops a run that has not started, and does not
  publish a run that ends afterwards. The issue keeps its status label: remove it by hand. For
  an epic, remove `factory:epic`; for one step of an epic, remove `factory:step` from its step
  issue ("Epics", below).
- **After the fix-rounds-exhausted notice.** The factory posts the notice (`fix-rounds-exhausted`,
  quoted above) on the pull request and sets `status:needs-human` on the issue. Nothing starts by
  itself. Read the run comments and the failed checks' logs. When a temporary fault, such as a
  network failure on the hosted runner, is the cause, rerun the failed jobs on GitHub first. Then
  either comment `/factory retry` or take the pull request over: a review or `/factory revise`
  starts a revise run, and a fix you push yourself starts nothing. The retry reads the head's
  checks. While one fails, a fix run starts at round 1. Once they have passed, no run starts and
  the pull request is handed over. While they are running, the factory waits for them, so you may
  comment right after the rerun. The retry stays in force until a run or a hand-off answers it:
  if you push a fix of your own while it waits and a check of the new head fails, the fix run
  starts.
- **After a fix run that failed.** The same holds: a fix run that could not make the checks pass
  (a flaky test it may not change, a fault on the runner) says why in its comment and waits.
  Rerun the check, comment `/factory retry`, and the pull request is handed over once the checks
  pass. A rerun alone starts nothing: the retry is what tells the factory to look again.

### Epics

An epic is an issue for a new app or a larger feature, labelled `factory:epic`. The factory turns
it into a design, then a plan, then one step issue and one pull request per step of the plan, and
a person merges each pull request before the next starts. The design is
`apps/<app>/docs/epics/<epic>-<slug>/DESIGN.md` and the plan is `PLAN.md` beside it, in the format
of `factory/PLAN_FORMAT.md`. `PLAN.md` on `main` is the authority for every step: the step issues
only mirror it. Each pull request of an epic has the life of any other: the three checks, the
second-model review, fix rounds, the hand-off and revise runs. The review of a design or a plan
pull request uses the prompt for documents. Runs are one at a time across the repository, for
epics, steps and small changes alike, the lowest issue number first. The first live epic went
through every part below except the three notices and a new app.

#### Starting an epic

Open the issue with the Epic form. Its App field names the app: the directory name of an existing
app under `apps/`, or, for an app that does not exist yet, a new kebab-case name of at most 64
characters, which the design run creates with `scripts/new_app.py`. A trusted person then applies
`factory:epic`. The App field counts only when the epic's author is in `trusted_logins`; a line
`app: <name>` in a trusted person's comment counts in any case, and the last one wins over the
form. An epic never falls back to the only app: without a usable name the factory posts
`needs-app`. When the author is outside the trusted list, the agent never sees the epic's text,
so a trusted person restates the request, and the app, in a comment.

#### What you see in each phase

| Phase | The epic shows | The pull request | Your part |
| --- | --- | --- | --- |
| Design | `status:design` | A draft from `factory/design-<epic>`, labelled `stage:design`, whose body starts with `Design for #<epic>. Merging it does not close the epic.` | Review it, steer it, and merge it when it is right. |
| Plan | `status:plan` | A draft from `factory/plan-<epic>`, labelled `stage:plan`, whose body starts with `Plan for #<epic>. Merging it splits the plan into step issues and does not close the epic.` | Review it, steer it, and merge it. |
| Steps | `status:building` | One draft per step from `factory/step-<step issue>`, labelled `stage:step`, whose body starts with `Closes #<step issue>` and the line `Step S<n> of the plan for #<epic>.` | Review and merge each step's pull request. |
| Done | `status:done` | None: the summary comment on the epic. | Check the epic and close it ("Ending an epic", below). |

A design or plan run comments on the epic, and a step run on its step issue; fix and revise runs
comment on the pull request they work on, as for a small change. The factory starts the plan once
the design is merged, on a later poll, and splits the plan once it is merged and `main` holds it.

**The split.** For each step of the plan the factory creates one step issue, titled
`S<n>: <title>` and labelled `factory:step`, and attaches it to the epic as a sub-issue. Its body
mirrors the step, says that the plan on `main` is the authority, and ends with a hidden marker
that ties the issue to its step. Do not edit a step issue's body: change `PLAN.md` instead. A step
issue whose marker is gone no longer counts, and the factory creates a new issue for its step.
The factory also keeps a checklist of the step issues in the epic's body, between the lines
`<!-- factory:steps:begin -->` and `<!-- factory:steps:end -->`, with a ticked box for each closed
one. Write nothing between those two lines, since each sync replaces what is there; the rest of
the body stays as you wrote it. The split makes at most ten writes in a poll, so a long plan
takes a few polls.

**The steps.** Steps run one at a time, in plan order. The next step is the first in the plan
whose issue is open, and it starts when every step before it is closed and every step its
`Depends on` names has a merged pull request. A step run is given the step's text from `PLAN.md`
on `main`, not the step issue's. When you merge a step's pull request, GitHub closes its step
issue (the factory closes it when GitHub did not), the checklist ticks it, and the next step
starts. A step issue shows `status:building` while it runs or its pull request is open,
`status:done` once that is merged, `status:queued` when it is next and held back, and no status
while it waits for earlier steps.

#### Steering an epic

Only trusted people steer, as for a small change. What each signal does:

- **A reply after a run's question** starts the stage that asked again: the design or the plan
  for a question on the epic, the step for a question on a step issue or its pull request. In the
  steps phase the epic itself asks nothing, so a comment there starts nothing.
- **`/factory retry`**, after a failure, `pr-closed` or `fix-rounds-exhausted`, starts that stage
  again, a fix run at round 1 and only while a check of the head fails ("Checks, fix rounds and
  the hand-off", above). After `pr-closed` on a design or plan, the run starts from the work
  branch and opens a new pull request. On the epic in its steps phase it starts nothing.
- **A review, or `/factory revise <instruction>`**, on any of the epic's pull requests starts a
  revise run on that pull request. What you ask on the design is never handed to a run on the
  plan: each phase reads only the comments written after the previous phase's merge.
- **`factory:pause`** on the epic holds back the epic's runs and those of all its steps; on a
  step issue, that step's runs.
- **`factory:halt`** on any open issue holds back every run.
- Pause and halt hold back runs only. The split, the notices, the hand-offs, the summary and the
  status labels go on, since they only follow from what a person merged or wrote.
- **Removing `factory:epic`, or closing the epic**, takes the epic and its step issues out of the
  factory: a run that has not started is dropped, and a run that ends afterwards is not
  published. The step issues keep their status labels. A closed epic keeps `status:done`, and
  otherwise loses its status label.

#### Changing a plan mid-epic

Merge a change to `PLAN.md` on `main`, through a pull request of your own. Its `repository` check
judges the change against the plan on `main`: keep every step's identifier, give a step you add a
number above every number the plan has (so it goes last), and never reuse the number of a step
you removed. On its next polls the factory follows the plan on `main`:

| Change | A step not started | A step in progress | A step closed |
| --- | --- | --- | --- |
| A step added | Its issue is created and attached, and the checklist gains it. | | |
| A step's text changed | Its title and body are rewritten. | `step-changed` on its pull request, or on its issue, and `status:needs-human`. A trusted reply has the next run build the new text on the step's branch. | Left alone. |
| A step removed | Closed as not planned. | `step-changed`. Close its issue and its pull request yourself. | Left alone. |
| The plan broken or deleted | Nothing is written, the epic gets `plan-invalid`, and no step starts. | Its pull request's life goes on, but it does not start again until the plan is valid. | Left alone. |

Any change to a step's section counts, a blank line between its lines included; spaces at the end
of a line and blank lines at the end of the step do not. The next step is always computed from the
plan on `main`, so a change to `Depends on` takes effect at once.

#### Taking a step over or dropping it

- **To take a step over**, remove `factory:step` from its step issue. The factory then starts no
  run for it and the split writes nothing to it, but it counts as open, so later steps wait until
  you close it. It counts as finished only when its merged pull request comes from the step's
  branch, `factory/step-<step issue>`: push your work there, or the step counts as dropped when
  you close it.
- **To drop a step**, close its step issue. It counts as closed, so later steps can start, and as
  dropped unless its pull request was merged. A step that depends on a dropped step does not
  start, and the epic gets `step-blocked`.
- **To bring a dropped step back**, reopen its issue. It is open again and is decided like any
  step: one that never ran starts in its turn, and one that ran follows its last run, so comment
  `/factory retry` after a failure or a closed pull request.
- **To hold a step**, apply `factory:pause` to its step issue.

#### The notices of an epic

`untrusted-author`, `needs-app`, `pr-closed` and `fix-rounds-exhausted` mean for an epic what they
mean for a small change, except that `needs-app` also comes for an epic's app. An epic and its
steps get three new notices besides them. Each notice sets `status:needs-human`.

- **`needs-app`**, on the epic: the factory cannot tell the app. In the design phase no usable
  name was given; from the plan phase on, the named app does not exist on `main`. A line
  `app: <name>` from a trusted person, naming an app that exists on `main` (or, for a design, a
  new name), is what makes it clear. In the design and plan phases, any trusted comment after
  the notice makes the factory decide the start again: it starts when an app can now be told, and
  posts the notice again when it cannot. In the steps phase a comment alone clears nothing, and
  the notice clears when the app can be told, such as after an `app:` line, or when the named
  app appears on `main`.
- **`plan-invalid`**, on the epic:

  > The factory cannot split this epic into steps: the epic's `PLAN.md` on `main` is missing, or it does not follow `factory/PLAN_FORMAT.md`. `python3 scripts/check_repo.py` names each problem. Merge a fixed `PLAN.md`, and the factory splits it on its next poll.

  It also comes when the app holds no directory for the epic, or two. Run the checker on a
  checkout of `main` to see each problem with its line, and merge a fix.
- **`step-blocked`**, on the epic:

  > The next step of this epic cannot start: a step it depends on was closed without a merged pull request. Reopen that step's issue to have it built, or merge a change to `PLAN.md` that removes the dependency.

- **`step-changed`**, on the step's open pull request, or on its step issue when there is none:

  > The text of this step in `PLAN.md` on `main` changed, or the step was removed from the plan, while the step was in progress. The factory does not guess which version to build. Reply here to have the next run build the step from its text on `main`, on this branch; for a removed step, close its issue and its pull request instead.

  It is posted once for each new text of the step. When the text changes back to what the step
  issue's body records, the notice no longer counts and the step goes on without a reply.

In the steps phase `needs-app`, `plan-invalid` and `step-blocked` answer no reply and no retry.
Each clears when its cause does: `needs-app` when an app can be told (a trusted `app:` line, or
the app on `main`), `plan-invalid` after a merge that gives `main` a valid `PLAN.md` and one
directory for the epic, and `step-blocked` after the dropped step's issue is reopened or a merge
to `PLAN.md` removes the dependency.

#### Ending an epic

When every step of the plan has a step issue and every step issue is closed, the factory posts one
summary on the epic and sets `status:done`. The summary starts with
`Every step of this epic is closed.` and lists each step with its issue and its pull request, or
says that it was closed without a merged pull request. Then the factory stops: the factory never
closes an epic. Read the summary, check the epic against what it says under "How we will know it
works", and close it. Until you do, a merged change to `PLAN.md` that adds a step starts the split
again, and the epic shows `status:building`.

#### Known limits

- The epic pipeline has run one live epic. That run did not reach an epic that creates a new
  app, the notices `plan-invalid`, `step-blocked` and `step-changed`, or a run still going when
  its pull request merges; those are tested offline only. The
  [plan of build step 4](plans/04-epic-pipeline.md#from-the-rehearsal) says what the run showed.
- The next phase can start up to ten minutes after a merge: when a fix or revise run on the
  design or the plan was published less than ten minutes before you merged it, the factory waits
  out those ten minutes first. Nothing is wrong, and no other run starts in that time.
- After a design that creates a new app merges, the plan needs the app on `main`. When GitHub does
  not list the new app's directory yet, the epic gets `needs-app`; reply with `app: <name>`.
- A notice that is still the factory's newest comment on the epic is not posted a second time when
  its cause comes back after it had cleared (`needs-app`, `plan-invalid`, `step-blocked`). The
  status label still shows it.
- A step's pull request can still change its epic's `PLAN.md`. Only the `factory-implement` skill
  forbids it, and nothing checks it, so look at the diff of each step's pull request for it.
- A start that fails on every poll keeps the factory's one start slot, and no other issue starts.
  The issue shows its working status although nothing runs. The dispatcher's log names the reason
  after `failed:`, such as `NotReady: a step this one depends on is not in the head of main the
  poll saw`. Remove the cause it names, or apply `factory:pause` to the issue so that the next one
  can start.
- A `step-changed` notice posted on a pull request is posted once more on the step issue when that
  pull request is closed. A step whose text changes, changes back and then changes to the first
  new text again while it is in progress is not told a second time.
- A checklist that would make the epic's body longer than GitHub allows (65,536 characters) is not
  written, and then no step of that epic starts until you shorten the body.
- An epic or a step issue that stays unreadable (more than a thousand comments is enough, since
  the factory reads ten pages of a hundred) keeps its finished jobs unpublished. The issue then
  holds every start in the factory, not only its epic's, until you close it. For a step issue,
  its epic's split, summary and steps wait too. Removing a label does not help a step issue.
- Detaching a step issue does not take it out of the epic: the factory attaches an open one again
  and gives it back `factory:step`. A closed one gets a new issue for its step; reopening and
  reattaching the old one then makes it the step's issue again, and the newer issue's pull request
  is left without the factory's attention until you close it. To take a step out, close its issue
  or remove `factory:step`.
- An open step issue of the factory that you attach to another issue as its sub-issue makes each
  poll's attach fail, and no step of its epic starts, until you detach it again.
- After the removal of the plan's highest step has merged, the check cannot see that a later
  change reuses its number. The new step then finds the old, closed issue and shows as closed, and
  a step that depends on it waits with `step-blocked`.
- An epic with more than 100 sub-issues cannot be read.

### Run comments

Every run leaves one comment: a `fix_issue` run on its issue, a `design` or `plan` run on the epic,
a `step` run on its step issue, and a `fix` or `revise` run on the pull request. Its first line
names the stage, for a fix run the round, the outcome word, the duration
and the model; the agent's summary, questions, reason and follow-ups come under fixed lead-ins, and
a hidden marker at the end names the job and the outcome. A revise run that ends **done** also
replies once in each review thread it answers, under the lead-in "The agent replies:", and
resolves the threads its change settled.

| Outcome word | Marker | What happened | What starts the next run |
| --- | --- | --- | --- |
| **done** | `done` | The agent finished, and its commits passed the checks. They are on the run's work branch, such as `factory/fix-<issue>`, and a draft pull request is open or updated; the comment links it. A fix or revise run pushes to the pull request's branch and may have no commit, and then its comment says that no commit was pushed and the branch is unchanged; it replaces the pull request's title and body only when it wrote new ones and the bot opened the pull request. | The hosted checks of the head: a fix run when they fail, the hand-off when they pass (above). |
| **needs input** | `needs_input` | The agent asked the numbered questions. Commits that passed the checks are on the work branch; a first run opens no pull request for them yet. | A comment by a trusted person. |
| **failed** | `failed` | The agent could not finish; the comment quotes its reason. | `/factory retry`, once the cause is fixed. |
| **timed out** | `timeout` | The run reached the stage's `timeout_minutes` in `factory/config.toml`, and its container was stopped. | `/factory retry` |
| **ended without a result** | `crashed` | The run ended with nothing to publish; a reason says why (below). | `/factory retry` |
| **not started** | `refused` | The runner refused the job before the agent started; a reason says why (below). | `/factory retry` |
| **work not published** | `rejected` | The result's text or its commits failed the dispatcher's checks, the work branch changed on GitHub while the run was going, or GitHub refused the push of the checked commits. The comment lists the problems, without quoting a secret or a host path, and the run's commits are not on the branch. | `/factory retry` |
| **waiting for the usage limit** | `usage_limit` | The subscription's usage limit stopped the run. | Time: the run starts again by itself (below). |

### Reasons

**Work not published** with "GitHub refused the push of the checked commits" means that a rule on
GitHub or a moved branch rejected the push. A network failure during a push is not a refusal: the
dispatcher retries it instead.

A run that is **not started** or **ended without a result** names its reason in the line "This
run ended because ...".

| Reason | Outcome word | The comment says it ended because | What to do |
| --- | --- | --- | --- |
| `firewall` | not started | the host's confinement check failed, so no agent was started | The firewall table is not loaded. Look at `systemctl status factory-runner-firewall` (section 3), run the check, then `/factory retry`. |
| `image` | not started | the agent image is missing or does not match the deployed harness | Rebuild the image as the runner (section 7, step 5), run the check, then retry. It follows an update that skipped the rebuild. |
| `toolchain` | not started | the app needs a toolchain the agent image does not have | The app's `factory.toml` on the work branch does not load, or names a toolchain version that `[agent.toolchains]` in `factory/config.toml` does not list. Fix the app's file in a pull request, or have a person add the toolchain to the configuration and the image; then retry. |
| `services` | not started | the app declares service containers, which this version does not run | Service containers are not built yet. Handle the issue by hand, or remove its label. |
| `request` | not started | the request for the agent could not be built | The job's `request.json` is missing or not what the runner expects, which happens when the two programs run different versions. Restart both from the same checkout (section 8), then retry. |
| `clone` | ended without a result | the repository could not be prepared for the agent | The runner could not clone the mirror or check out the work branch in time. Check that the runner can read `/srv/factory/mirror` (section 2) and that its work directory has disk space, then retry. |
| `max_turns` | ended without a result | the run used all its turns | The agent used the stage's `max_turns`. For a `fix_issue` run the issue is probably more than one small change: split it, or make it an epic, or retry. For a fix or revise run, read the transcript (below), then retry or take the pull request over. |
| `agent_error` | ended without a result | the agent stopped with an error | The agent ended without a valid result file. Read the transcript (below); a retry often succeeds after a temporary error of the service. |
| `internal` | ended without a result | the factory hit an internal error | The runner failed in an unexpected way, Podman could not start the container, the runner was stopped during the run (a restart or an update ends a run this way), the dispatcher could not read the run's record, or publishing the run failed eight times. Read both logs, then retry. |

### The usage limit

When the subscription's usage limit stops a run, the comment says **waiting for the usage limit**
and when the run starts again: at the reset time the agent reported, when that lies within the
next six hours, and otherwise 30 minutes later (`usage_limit_backoff_minutes` in
`factory/config.toml`). The issue shows `status:queued`, and no run starts anywhere until then.
Then the issue starts again by itself, in its turn. A second limit in a row edits that comment
instead of adding another.

When GitHub's own rate limit runs out, the dispatcher logs it and waits until the limit resets: at
least a minute, at most an hour. A GraphQL call that GitHub refuses for its rate limit, which GitHub
answers with a normal reply and no reset time, counts the same way and waits a minute.

### When nothing seems to happen

- **`status:building` and no new run comment for a long time, with no run going on.** Publishing
  a finished run fails again and again; the dispatcher's log names the job and the error of each
  attempt, with a growing delay between attempts. After eight failed attempts the factory posts
  an internal-error comment by itself and sets `status:needs-human`. Removing `factory:fix` drops
  the job at once.
- **`status:building`, and the runner's log shows nothing new.** A healthy run logs nothing
  between the runner claiming the job and its end, which can take up to the stage's time limit.
  The runner is gone when `systemctl --user status factory-runner.service` shows the service
  inactive, or when `podman ps`, as the runner, lists no container whose name starts with
  `factory-` while the issue still shows `status:building`. Its job stays running. Restart the
  runner (`systemctl --user restart factory-runner.service`, as the runner): it records the job as **ended without a
  result** with the reason `internal`, and `/factory retry` runs it again.
- **An open pull request, `status:building`, and no run or hand-off after a done run or after
  `/factory retry` on a failed fix run.** The checks
  of its head are pending: one of `repository`, `apps` and `review` is missing, cancelled or
  skipped, and no notice says so yet. The pull request's Checks tab shows which; rerun it there.
  When the checks pass but no hand-off comment appears, the dispatcher's log names the failed
  action, `hand the pull request over for review`, which it tries again on every poll.
- **A review that starts nothing.** Only a review by a trusted person that requests changes or
  leaves comments counts; an approval does not. A review written while a run is going on waits
  for that run to be published. A review older than the newest revise job is taken as answered.
- **A merged pull request on an issue that is still open.** The issue shows `status:done` and the
  factory starts nothing more for it. Close the issue, or open a new issue for more work.
- **A label applied by someone outside `trusted_logins`.** Nothing happens. A trusted person
  removes `factory:fix` or `factory:epic` and re-applies it.
- **An issue that lost `factory:fix` or `factory:epic` keeps its status label.** The factory no
  longer looks at the issue, so it does not remove the label: remove it by hand.
- **An issue the dispatcher does not act on, and a log line that it could not be read in full.**
  The usual cause is the dispatcher's own read limits: more than ten pages of comments or events,
  or a page over 10 MB. The other issues go on; this one, and a job it has, waits. Remove the
  flood of comments, or remove the label `factory:fix`; when neither is possible, move the
  request to a new issue. An epic or a step issue that cannot be read holds every start in the
  factory, and a step issue holds its whole epic: close it ("Known limits" of "Epics").
- **An epic whose plan merged, and no step issues yet.** The factory reads the plan from its
  mirror at the head of `main`, and waits while that head does not yet hold the plan's merge:
  GitHub can show the merge a moment before `main` moves. It goes on by itself, usually within a
  poll or two. When it does not, the dispatcher's log says why, for example
  `the mirror lacks the head of main, so the epics that need their documents wait`.
- **A step issue with no status label.** It waits for an earlier step: it starts only when it is
  the first open step of the plan, every step before it is closed, and every step it depends on
  has a merged pull request. After you merge a step, the next starts once the factory has closed
  the merged step's issue and updated the checklist, a poll or two later.
- **A pull request merged while a run on it was going on.** The run is published on that pull
  request without its commits, and its comment says so. The factory gives a published run ten
  minutes for its comment to show among its issue's comments. This one is on a pull request the
  epic no longer reads, so the next phase starts only ten minutes after the run was published,
  and no run starts anywhere until then.
- **A long plan, or many changes at once.** The split makes at most ten writes in a poll and
  leaves the rest to the next polls; no step of the epic starts while writes are left. The log
  says `the split made as many writes as one poll may; the rest waits for the next poll`.

### Logs, transcripts and job files

- The dispatcher's log, as the dispatcher: `journalctl --user -u factory-dispatcher`, with `-f` to
  follow it. The runner's, as the runner: `journalctl --user -u factory-runner`. The dispatcher
  logs each action it takes, such as `issue #12: start a fix_issue run for app <app>`,
  `issue #12: start a fix run (round 2) for app <app>` or
  `issue #12: hand the pull request over for review`, and the end of each publication, as
  `job <job-id>: published as <outcome word>`. For an epic it also logs actions such as
  `issue #30: start a design run for app <app>`,
  `issue #30: sync the step issues with the plan (3 writes)`,
  `issue #30: post the plan-invalid notice` or `issue #30: post the epic's summary`, and why a
  split wrote nothing, such as
  `issue #30: the plan changed since the poll; the split waits for the next one`. A warning
  that starts `issue #30: the split planned writes that were already made` on poll after poll
  means the factory and GitHub disagree about the epic's step issues, and no step of that epic
  starts until they agree: look at the step issues under the epic. A start that is held back
  says why in words, such as a step it depends on whose merge is not on `main` yet. A line names
  the action or the job and the kind of error, or for a poll that failed GitHub's own message,
  never a secret and never the text of an issue. Where a user's journal is not kept apart,
  root reads the same lines with `journalctl --user-unit factory-runner.service`.
- The transcripts, as the runner: `~/.local/state/factory/transcripts/<job-id>.jsonl`, the Claude
  CLI's stream of JSON events, and `<job-id>.err`, its error output, in `FACTORY_WORK_DIR`. Only
  the runner can read them, and they are deleted after 14 days. They can hold anything the agent
  read, so they stay on the host.
- The job files: `/srv/factory/spool/jobs/<job-id>/` holds what the dispatcher wrote:
  `request.json`, `job.json`, `context.md`, for a revise job `threads.json`, the review threads
  its context shows, and later `settled.json`, the outcome it settled on,
  `attempts.json`, how many publications failed and when the first did, and `closed.json`, when
  and why it closed the job. `/srv/factory/spool/runs/<job-id>/` holds what
  the runner wrote: `claimed.json`, `run.json` (status, reason, duration, model and turns),
  `result.json` and `commits.bundle`. A closed job is deleted after 14 days, its run with it.
- A job id reads `<start-time>-<stage>-<issue>-<random>`, such as
  `20261127T101500Z-fix_issue-12-1a2b3c4d` or `20261127T113000Z-fix-12-5e6f7a8b`, and the hidden
  marker of each run comment names it. `ls /srv/factory/spool/jobs | grep -- '-12-'` lists the
  jobs of issue 12. The issue of a design or plan job is the epic, and that of a step job is the
  step issue; its `job.json` names the epic as `epic` and the step as `step_id`.

### Checks and single steps

- `python3 -m factory.dispatcher --dry-run` prints what one poll would do and writes nothing.
- `python3 -m factory.runner --check` checks confinement, the image and the spool; it writes
  nothing but the work directory and a temporary file in it.
- `python3 -m factory.dispatcher --once` makes one real poll and exits; stop the dispatcher's
  service first, since it holds the lock.
- `python3 -m factory.runner --once` handles at most one job and exits; stop the runner's service
  first, since it holds the lock.

Each needs its user's environment files loaded, as in section 7.

## 10. Removing everything

As the runner:

```sh
systemctl --user disable --now factory-runner.service
rm ~/.config/systemd/user/factory-runner.service
podman system reset --force
```

As the dispatcher:

```sh
systemctl --user disable --now factory-dispatcher.service
rm ~/.config/systemd/user/factory-dispatcher.service
```

Close every shell of the two users. Then, as root:

```sh
loginctl disable-linger factory-dispatcher factory-runner
loginctl terminate-user factory-dispatcher factory-runner
systemctl disable --now factory-runner-firewall.service
rm /etc/systemd/system/factory-runner-firewall.service /etc/factory/runner-firewall.nft
rmdir /etc/factory
rm -r /etc/systemd/system/user-<runner-uid>.slice.d
systemctl daemon-reload
userdel --remove factory-dispatcher
userdel --remove factory-runner
groupdel factory
rm -r /srv/factory
```

On GitHub, uninstall the App from the repository and delete its private key, or delete the App.
The Claude token stays valid until it expires or is revoked in the Claude account; deleting
`claude.env` does not end it. The factory's branches, pull requests, comments and labels stay on
GitHub until a person removes them.
