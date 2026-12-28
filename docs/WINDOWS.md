# Nerva on Windows and in WSL 2

Nerva runs on Windows 11 itself, and in the Linux that Windows can bring along (WSL 2). Start with Windows itself:
it needs nothing else, and only there can Nerva use the programs on your desktop. Take WSL 2 when your projects live
in Linux, or when you want Nerva to hold the programs it starts to a list of hosts.

## What works where

<!-- host-matrix: python scripts/host_matrix.py --write -->
| Nerva can | on Windows itself | in WSL 2 |
|---|---|---|
| Read, change and delete files in your folders, and take a change back | yes | yes |
| Bring back what a command deleted | yes | yes |
| Keep its own data readable for your account alone | yes | yes, on the drive of the Linux |
| Run a program after your yes | yes | yes |
| Run `npm`, `npx` and the like | yes, with Node.js for Windows | yes, with Node.js in the Linux |
| Run a `bash` script | yes, with Git for Windows | yes |
| Read a path that you copied from the other side | yes | yes |
| Let a job run a Python script | yes | yes |
| Show folders under **Settings → Files** | yes | yes |
| Run programs while you limit where Nerva may connect | no: they are not started | yes |
| Shut a coding agent, or a sub-agent's commands, into a copy of the project | no: they are not started | yes, with `bubblewrap` |
| Run Python that the model wrote in a container | yes, with Docker | yes, with Docker |
| Use its own browser | yes, with Google Chrome | yes, with Chrome or Chromium in the Linux |
| See and use the programs on your Windows desktop | yes | no |
| Take a picture from the clipboard into `nerva chat` | yes | yes |
| Keep the key of its encrypted store in a keychain | yes | yes, with a keyring or `pass` in the Linux |
| Trust what Windows trusts, such as a company's proxy | yes | no: name the file in `NERVA_CA_BUNDLE` |
| Start by itself (`nerva service install`) | yes, when you sign in | yes, when the Linux starts, with `systemd` |
| Keep the computer awake while it answers | yes | no |
| Read the memory of an NVIDIA card | yes, with its driver | yes, with the driver of Windows |
<!-- /host-matrix -->

To try each line on your own computer, run this in Nerva's folder, on the side you use:

```bash
python scripts/host_matrix.py
```

"not yet" names something that has to be installed first. "DIFFERS" means that this page is wrong about your computer:
[please report it](OFFICIAL_SOURCES.md). It starts no hub, sends nothing and changes no setting. On Windows write
`.venv\Scripts\python` in place of `python`.

## On Windows itself

Install with `INSTALL.bat` or `install.ps1` ([how](INSTALL.md#windows-11)), and start with `START.bat`.

- **Start with your sign-in:** `.venv\Scripts\python scripts\nerva.py service install --now`. To start with Windows, before
  anybody signs in, use [the service](../deploy/windows/README.md).
- **Your data** is in `memory_logs` in Nerva's folder, or in the folder that `NERVA_HOME` names. Choose a folder that only
  you can open and that no program such as OneDrive copies. `nerva doctor` says when another account can read it, and
  `nerva doctor --fix-acl` closes it.
- **Update** with `UPDATE.bat`, after you closed Nerva: Windows does not replace a file that is in use. An update that was
  cut off [is repaired by running it again](UPGRADE.md#when-an-update-was-cut-off-h624-h695).
- **A command** is one program with its arguments, as in `git status`. `npm` and `npx` work by their short names. For `dir`,
  `copy` and other words of the command line, write `cmd /c dir`. `bash` needs [Git for Windows](https://git-scm.com/download/win).
- **A folder** may be written `C:\dev\app`, or `/mnt/c/dev/app` as WSL does.
- **`python` opens the Microsoft Store?** Then no Python is installed, or Windows finds its own stand-in first. Install Python
  3.12 with `winget install Python.Python.3.12`, and open a new window.

## In WSL 2

In PowerShell, once:

```powershell
wsl --install -d Ubuntu-24.04
```

Then in the window of the Linux:

```bash
sudo apt update && sudo apt install -y git python3-venv bubblewrap
curl -fsSL https://raw.githubusercontent.com/andrei649/jarvis-hub/main/install.sh | bash
```

Open `http://127.0.0.1:8080/v2` in the browser of Windows.

### Keep Nerva and its data in the Linux

Put both under your home folder there, as the installer does, and not under `/mnt/c`. On a drive of Windows, a file has
none of the rights that Linux sets, so another account of the computer could read your data, and databases can lock up.
It is slower too. `nerva doctor` warns when the data is on such a drive.

Nerva may still work on files of Windows: name the folder in `NERVA_FILE_ROOTS`, as `/mnt/c/dev/app` or as `C:\dev\app`.
From Windows you reach the files of the Linux under `\\wsl.localhost\Ubuntu-24.04`.

Give each side its own data. Two hubs on one folder can damage it, and a hub cannot rely on seeing one that runs on the
other side. To move, [make a backup](manual/backup.md) on one side and restore it on the other. To run both at once, give one
another port with `NERVA_PORT`.

### A model server on Windows, Nerva in the Linux

`127.0.0.1` in the Linux is the Linux, so LM Studio or Ollama on Windows is not found there at first. Let both sides share
it. Write this into the file `.wslconfig` in your user folder on Windows, then run `wsl --shutdown` in PowerShell:

```ini
[wsl2]
networkingMode=mirrored
```

After that the usual addresses work, and the model server need not be opened to your network. This needs Windows 11 22H2
or later. Without it, Windows has an address of its own, which can change with each start:

```bash
ip route show default | awk '{print $3}'
```

Then let the model server listen on your network, allow it in the firewall of Windows, and name it for Nerva, for example
`NERVA_LM_STUDIO_URL=http://ADDRESS:1234` or `NERVA_OLLAMA_URL=http://ADDRESS:11434`. Everybody in your network can then use
it, unless the firewall stops them.

The other way needs nothing: the browser of Windows reaches Nerva in the Linux under `127.0.0.1`.

### Keep it running

`nerva service install --now` makes a service that starts with the Linux, if the Linux has `systemd`; a new Ubuntu has. Two
more things are needed, because Windows ends a Linux that no window uses, also while a service runs in it:

```bash
loginctl enable-linger
```

```powershell
schtasks /Create /TN "Nerva in WSL" /SC ONLOGON /TR "wsl.exe -d Ubuntu-24.04 --exec sleep infinity"
```

The second keeps the Linux open from your sign-in on. Run it in a PowerShell that you opened as administrator. At each
sign-in it opens a window: make it small, and do not close it.

### The graphics card

Install the driver of the card on Windows only. The Linux gets it from there, and a driver of its own would break that.
`nvidia-smi` in the Linux shows the card when it works. [vLLM](GPU_RUNBOOK.md) runs only in the Linux.

### When it does not work

| What you see | Why | What to do |
|---|---|---|
| `windows_program_under_wsl` | The command names a program that is only installed on Windows, such as `npm`. | Install it in the Linux. |
| `windows_program_not_held` | You limit where Nerva may connect, and a program of Windows cannot be held to that. | Use a program of the Linux. |
| Every request to the internet fails, because a certificate is not trusted | Your company checks the connections, and only Windows knows its certificate. | Export it from Windows as a `.pem` file, and name that in `NERVA_CA_BUNDLE`. |
| Nerva is gone some time after you closed the window | Windows ended the Linux. | [Keep it running](#keep-it-running). |
| The clock of the Linux is wrong after sleep | Windows held the Linux still. | `sudo hwclock -s`, or `wsl --shutdown` and start again. |

## How this page is kept true

The table is made from the list in `scripts/host_matrix.py`. On one computer, a job tries that list on Windows itself and in
WSL 2, and runs the same tests on both: change files, take a change back, restart, crash and start again. It fails when an
answer differs from the table, or when a test runs on one side only. It is
`.github/workflows/h626-windows-wsl-native.yml`, and it uses Windows Server 2025, which shares its system with Windows 11.
