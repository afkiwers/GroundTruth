# Compute server

Running the heavy analyses on other machines on the network. Back to the [README](../../README.md).

The heavy analyses (Simulate, Suggest fixes, Check in Simulate, Compare what-if, Thermal, Current capacity) can run
on a powerful PC on the local network while you work in KiCad on your own machine:

```sh
groundtruth serve [--host 0.0.0.0] [--port 8765] [--workers 1] [--gpu auto] [--threads -|auto|N] [--keep-hours 24] [--log server.log]
                  [--key-file FILE] [--new-key] [--show-key]
                  [--lead | --no-lead] [--peers HOST,...] [--beacon-port 8766]
```

`--threads` defaults to `-`: each job's own Preferences (`auto` or a number decides for every job). **GPU.** `--gpu` (server.json `"gpu"`) `auto`, the default, runs each job as its user chose in Preferences: GPU auto uses the server's GPUs when they are there and faster, GPU off never. `on` or `off` decides for every job, whatever its user chose (until 2026-11-17 the server's `auto` overrode a user's off). The service reads `C:\ProgramData\GroundTruth\server.json` only when it starts: restart it after a change. Where the settings are: the Windows service `C:\ProgramData\GroundTruth\server.json`, the Mac service `/Library/Application Support/GroundTruth/server.json`, a server in a window `%LOCALAPPDATA%\GroundTruth\server.json` (Mac / Linux `~/.groundtruth/server.json`); `--key-file` moves only the key, not the settings or the jobs.

**Several servers form a cluster** when they share the access key, run the same GroundTruth version and their clocks agree within 2 minutes (a plugin's requests within 5: keep Windows time sync on; a server whose clock is off is silently not found): they find each other on the local network (signed
UDP beacons, port 8766) and the first to find another becomes the lead (`--lead` makes one the lead; `--peers` adds
servers on another subnet). `install_server.cmd install --key` joins a further server to the cluster (asks for the
key), Test connection and `install_server.cmd status` show the members, Preferences' **Find servers** lists the servers
with the user's key. **A Simulate is split over the cluster** by item (signal nets, power stages, motor bridges, DC-load rails, PDN rails): a
member passes it to the lead (if the lead does not answer, the member takes it and splits it itself), the lead spreads the items over the servers that answer and joins the parts into the same
result one server gives (analysis/split.py, remote/split.py).

**As a background service** (recommended): unzip the server package from the GitHub release
(`groundtruth-server-<version>-<commit>.zip`, next to the KiCad package; built locally by `tools/make_server_package.py`) on the server and double-click `install_server.cmd` (as administrator; KiCad 10 must
be installed there): it installs into `C:\ProgramData\GroundTruth` with its own libraries, opens the firewall
port, registers a scheduled task that starts the server at boot as SYSTEM, and shows the address and key
(`install_server.cmd status | log | key | stop | start | uninstall [--purge]`: the folder is for administrators only,
so read the logs with `install_server.cmd log [--find TEXT] [--lines N]`; `uninstall` keeps the key, settings, jobs and
logs unless `--purge`; `--cuda cu126` for an NVIDIA GPU, `cu128` for RTX 50 cards, `cu118` for old drivers; Intel MKL
and the AMD Radeon builds come from the plugin's Server administration › Options…; its README.md).
**Remote updates**: a server installed with `--remote-update on` (asked on a first install) is updated from the
plugin: Preferences › Compute server › **Server administration…** lists the cluster's servers with their versions, and **Update** (one server) or **Update all**
installs the plugin's own version on the out-of-date ones (when jobs are running on one you are asked whether the update waits until they have finished or cancels them now; it never cancels a job unasked; a new server that does
not stay up is rolled back by the service). Only packages signed with the release key whose public half came in the server package
last installed by hand are taken (every official release's: `tools/release_key.pub`) (`tools/make_pcm_package.py` signs; the key is in
`%LOCALAPPDATA%\GroundTruth\release\` of the build PC, or the release workflow's encrypted secret, never in the
repository; `tools/release_key.pub` is its public half, and a build with any other key stops), and only newer ones.
**On a Mac** (Apple Silicon or Intel): unzip the same package and
double-click `install_server.command` (the first time: right-click, Open, Open), then type the Mac's password. It
installs into `/Library/Application Support/GroundTruth` as the launchd daemon `com.groundtruth.server` (starts at
boot) with a Python 3.11 or newer (KiCad for macOS brings 3.9: install Python 3.13 from python.org first), allows it in the
macOS firewall and shows the address and key; `./install_server.command status | log | key | stop | start | uninstall`,
`install --key` joins a cluster. A Mac solves on its CPU only (no CUDA; Apple GPUs have no double precision).
**Or in a window:** on the server, double-click `groundtruth_server.cmd` in the installed plugin's folder (it runs the server with the Python environment KiCad made for the plugin; KiCad itself need not run; the plugin's Help, "Compute server: set up and run", has the steps). Every start shows the access key (made on the first start, kept in `%LOCALAPPDATA%\GroundTruth\server.key`), the addresses to enter and a READY line. In the plugin:
Preferences, **Compute server**: run analyses on a GroundTruth compute server, its address and the key (masked: the
eye beside it shows it after Windows Hello verifies you, or, without Windows Hello, after the administration
password); **Test connection**. Simulate and Suggest fixes are **handed over**: the window is free at once, the **Server jobs** tab
lists the job, and its result comes back by itself whenever the server can be reached (a sleeping laptop or a night at
home only delay it) and is shown, or offered there (Show results). Only the user cancels a job (Cancel job, or
Remove from list, which also takes it off the list; a job whose server can't be reached any more is removed after a
second question). Clear past jobs… (in Server administration, below) removes every past job (shown, failed,
cancelled, lost) from this computer's list at once; queued, running and unshown jobs stay. Check in Simulate,
Compare what-if, Thermal and Current capacity run there too while the window waits (Thermal with its electro-thermal rounds as one job: each round's DC paths are solved on the server too). Jobs queue first come, first
served (`workers` at once; with as many workers as GPUs, one GPU each); every job lives on the server's disk, so a
restart keeps the queue and the results; a result waits 24 h (`keep_hours`; Server administration › Keep results changes it from the plugin, 1-720 h, at
once and saved to `server.json`) and is removed once fetched. A server in a window keeps its
settings in `%LOCALAPPDATA%\GroundTruth\server.json` (made on the first start; command-line options override them). A server
that can't be reached when a job starts offers to run it locally. Requests and results are signed (HMAC-SHA256 with the
key, no replay) and only GroundTruth's own data is unpickled; the traffic is not encrypted (local network only). The
server must run the same GroundTruth code (and NumPy major version) as the plugin, otherwise it refuses the job.

**Server administration.** Preferences, Compute server, **Server administration…** opens one window for
everything password-guarded: the servers' versions with **Update** / **Update all**, **Options…**, **Keep results**
(how long the selected server keeps a finished result, 1-720 h, `POST /v1/settings`), **Clear past jobs…** and
**Change password…**. It asks for this computer's administration password when it opens (the first time: choose one,
at least 6 characters); only its salted PBKDF2 hash is kept, in ui.json under `past_jobs_password`. The password is
this computer's own and the server does not know it: the server takes these requests from anyone with its access key,
so whoever has the key can change how long results are kept, install or remove the optional packages and update it to
a newer signed build. Treat the key accordingly.

**Options from the plugin.** Server administration, **Options…** installs or removes the selected server's optional packages without anyone at the server: a GPU build of PyTorch (NVIDIA `cu118` / `cu126` / `cu128`, or AMD Radeon's build for its chip) and the Intel MKL sparse solver. It shows what the server offers and has, and asks again before starting. The server installs the package from its maker's own index once no job is running, then looks for its GPUs again; pip's output is in `options.log` in the server's folder. A server takes this only as the installed service and only for the names of its own fixed list (`remote/options.py`): the plugin sends an option's name, never a package name or an address, in a request signed with the server's key.
