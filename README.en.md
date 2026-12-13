# Amnezia Live

Amnezia Live is an unofficial Windows editor for AmneziaVPN split-tunneling exceptions. Edit which apps and IPv4 destinations connect directly while AmneziaWG stays connected. Changes apply to new connections.

[Русский](README.md) · [Changelog](CHANGELOG.md#english) · [License](LICENSE.txt) · [Third-party notices](docs/THIRD_PARTY.md)

![Portable Sites and IP editor with example domains and addresses](docs/sites.png)

## Compatibility

The tested configuration is **Windows 11 x64** with **AmneziaVPN 5.1.1.10 x64**, an active **AmneziaWG** tunnel, and one primary Wi-Fi or Ethernet adapter. The editor checks the AmneziaVPN client, service, and driver builds and blocks edits when they differ from the expected builds. In AmneziaVPN, enable split tunneling in **Direct** mode for the list you want to edit. The Amnezia Live interface is currently in Russian.

## Set up

Download `AmneziaLive-Setup-1.3.0-x64.exe` from **Releases** on GitHub. The installer is unsigned. Run it from the Windows account that will use the editor and approve UAC under that same account. Setup installs the Amnezia Live Routes service, which runs automatically as `LocalSystem`. After setup, launch `AmneziaLive.exe` from `C:\Program Files\Amnezia Live` normally. The service handles site route changes without additional UAC prompts.

To uninstall, close the editor and run the **same installer** with `--uninstall` from that account. This requires administrator approval and removes the service and its temporary rules. Your saved AmneziaVPN lists and local backups remain.

For portable use, [build the app](#build-and-test), keep the entire `.build\release\AmneziaLive` folder together, and run `AmneziaLive.exe` alongside `_internal`. Portable site route changes prompt for UAC. To make several site edits with one prompt, open **Один UAC на сеанс** (one UAC prompt per session) before editing or launch the portable app with `--sites-session`. Close the administrator session window when finished. Applied rules can remain active until you remove them or the VPN session changes. App edits use the AmneziaVPN service without a UAC prompt in either mode.

## Edit exceptions

1. Keep AmneziaWG connected. Open **Приложения** (Apps) or **Сайты и IP** (Sites and IP).
2. In Apps, add a local `.exe` on NTFS or remove an existing entry. Keep at least one app in the list. In Sites and IP, add an HTTP(S) URL, an exact domain, or a public IPv4 address. Add subdomains individually. Existing subnet entries are read-only.
3. Select **Применить** (Apply) to save and apply changes for the current tab. Check with a new connection. Restart the affected app if it keeps using an existing connection.

For domain entries, Amnezia Live takes the hostname and saves the system DNS result for public IPv4 addresses at the time of the edit. Add the domain again to refresh DNS. URL paths and ports do not limit the route. IPv6 connections and connections to different addresses may still use the VPN.

**A direct IPv4 route applies to every app and site using that address.** Services reached directly can see your regular public IP address. Remove the relevant entries and apply to undo an exception. A shared IP stays direct if another entry still uses it.

Changes are saved to the current Windows account's AmneziaVPN lists. One previous version of each edited list is kept in `%LOCALAPPDATA%\AmneziaLive`. AmneziaVPN may display a cached list until it restarts. Refresh the editor and check new connections after changing networks or reconnecting the VPN.

## Build and test

Use Windows x64, PowerShell 7, and Python 3.12 x64 on `PATH`. Run these commands from the project root.

```powershell
.\Build.ps1
.\Test.ps1
```

`Build.ps1` installs pinned dependencies into `.build\venv`, runs the tests, and builds the portable folder at `.build\release\AmneziaLive`. `Test.ps1` runs Python tests and offscreen UI checks using the prepared virtual environment.

For the installer, also install the Visual C++ x64 build tools, Windows SDK, and x64 .NET Framework 4.x C# compiler. Run `.\Package.ps1` to build and test the app and native service and write `.build\AmneziaLive-Setup-1.3.0-x64.exe`.

## Attribution and license

Amnezia Live is an independent project and is unaffiliated with the AmneziaVPN team. The [Qt Remote Objects IPC interface](src/ipc_interface.rep) comes from the upstream AmneziaVPN 5.1.1.10 source. Amnezia Live is distributed under the [GNU General Public License, version 3](LICENSE.txt).
