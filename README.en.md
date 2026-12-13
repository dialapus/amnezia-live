# Amnezia Live

Amnezia Live is an unofficial Windows editor for AmneziaVPN split-tunneling exceptions. Edit which apps and IPv4 destinations connect directly while AmneziaWG stays connected. Changes apply to new connections.

[Русский](README.md) · [Changelog](CHANGELOG.md#english) · [License](LICENSE.txt) · [Third-party notices](docs/THIRD_PARTY.md)

Version **1.4.1** brings a dark theme inspired by AmneziaVPN 5.1.1.10 to both tabs and their dialogs, with updated buttons, switches, and app icon.

![Sites and IP tab with example entries](docs/sites.png)

## Compatibility

The tested configuration is **Windows 11 x64** with **AmneziaVPN 5.1.1.10 x64**, an active **AmneziaWG** tunnel, and one primary Wi-Fi or Ethernet adapter. The editor checks the AmneziaVPN client, service, and driver builds and blocks edits when they differ from the expected builds. In AmneziaVPN, enable split tunneling in **Direct** mode for the list you want to edit. The Amnezia Live interface is currently in Russian.

## Set up

Download the x64 installer from [Releases](https://github.com/dialapus/amnezia-live/releases) or [build it from source](#build-and-test). The installer is unsigned. Verify its SHA-256 against the build checksum before running it. Run it from the Windows account that will use the editor and approve UAC under that same account. Setup installs the Amnezia Live Routes service, which runs automatically as `LocalSystem`. Launch **Amnezia Live** from the **Start** menu. The service handles site route changes without additional UAC prompts.

To upgrade from **1.4.0** or **1.3.0**, run the **1.4.1** installer over the existing installation. Before upgrading or uninstalling, close the installed editor in all Windows sessions. If any temporary Amnezia Live routes are active, remove the corresponding temporary exclusions or wait for the VPN session to end. Approve UAC under the Windows account that was used for the original installation.

Before replacing files, setup verifies the previous installation's files and checks that the route service belongs to that installation and Windows account. It preserves the existing Start menu shortcut and restarts only the Amnezia Live Routes service.

To uninstall version 1.4.1, select **Amnezia Live** in **Settings → Apps → Installed apps**. Uninstall requires administrator approval. Your saved AmneziaVPN lists and local history remain. In version 1.3.0, launch `AmneziaLive.exe` from `C:\Program Files\Amnezia Live`. To remove 1.3.0, close the editor and run that version's installer with `--uninstall` from the account used for installation.

Select **Обновления** (Updates) to check the latest public GitHub release. The editor compares versions and offers to open the release page when a newer version is available. Download and run the installer manually.

For portable use, [build the app](#build-and-test), keep the entire `.build\release\AmneziaLive` folder together, and run `AmneziaLive.exe` alongside `_internal`. Portable site route changes prompt for UAC. To make several site edits with one prompt, open **Один UAC на сеанс** (one UAC prompt per session) before editing or launch the portable app with `--sites-session`. Close the administrator session window when finished. Applied rules can remain active until you remove them or the VPN session changes. App edits use the AmneziaVPN service without a UAC prompt in either mode.

## Edit exceptions

1. Keep AmneziaWG connected. Open **Приложения** (Apps) or **Сайты и IP** (Sites and IP).
2. In Apps, add a local `.exe` on NTFS, choose one through **Из запущенных…** (From running apps), or remove an existing entry. Keep at least one app in the list. In Sites and IP, add an HTTP(S) URL, an exact domain, or a public IPv4 address. Add subdomains individually. Existing subnet entries are read-only.
3. Select **Применить** (Apply) to save and apply changes for the current tab. Check with a new connection. Restart the affected app if it keeps using an existing connection.

Optionally enable **Ctrl+Alt+F8** on the Apps tab. While the editor is open, press the shortcut in the window of the app you want to add. The app goes into the draft until you select **Применить** (Apply).

![Apps tab](docs/apps.png)

### Routes and DNS

The **Маршрут** (Route) column shows the interface Windows selects for each saved IPv4 address. The editor refreshes the status about every 10 seconds while the tab is visible and has no draft changes. An entry can show direct, VPN, or mixed routing across its addresses. The editor also reports other interfaces and unconfirmed routes. Subnet entries show the entry type without inferring a route for the entire subnet. The status describes Windows routing. Use a new connection to check whether a site is reachable.

For domain entries, Amnezia Live takes the hostname and saves the system DNS result for public IPv4 addresses at the time of the edit. Select **Проверить DNS** (Check DNS) to compare the addresses manually. Optionally enable **Следить за DNS** (Watch DNS) to check saved domains every five minutes while the editor is open, up to 32 domains per batch. Review the addresses to add or remove, select the domains you want, and choose **В черновик** (Add to draft). Then select **Применить** (Apply) on the tab. URL paths and ports do not limit the route. IPv6 connections and connections to different addresses may still use the VPN.

**A direct IPv4 route applies to every app and site using that address.** Services reached directly can see your regular public IP address. Remove the relevant entries and apply to undo an exception. A shared IP stays direct if another entry still uses it.

AmneziaVPN may display a cached list until it restarts. Refresh the editor and check new connections after changing networks or reconnecting the VPN.

### List history

The editor saves the previous list before an edit. It retains up to 20 recent snapshots per VPN profile and list type and skips consecutive duplicates. History is stored locally and protected by Windows DPAPI in the `CurrentUser` scope. The editor starts collecting history with edits in 1.4.0. Backups from earlier versions are not imported.

Select **История** (History) on the relevant tab, choose a snapshot, and preview which entries will be added, changed, or removed. Select **Восстановить** (Restore) to apply the snapshot.

## Build and test

Use Windows x64, PowerShell 7, and Python 3.12 x64 on `PATH`. Run these commands from the project root.

```powershell
.\Build.ps1
.\Test.ps1
```

`Build.ps1` installs pinned dependencies into `.build\venv`, runs the tests, and builds the portable folder at `.build\release\AmneziaLive`. `Test.ps1` runs Python tests and offscreen UI checks using the prepared virtual environment.

For the installer, also install the Visual C++ x64 build tools, Windows SDK, and x64 .NET Framework 4.x C# compiler. Run `.\Package.ps1` to build and test the app and native service and write the installer and its SHA-256 checksum to `.build`.

## Attribution and license

Amnezia Live is an independent project and is unaffiliated with the AmneziaVPN team. The [Qt Remote Objects IPC interface](src/ipc_interface.rep) comes from the upstream AmneziaVPN 5.1.1.10 source. Amnezia Live is distributed under the [GNU General Public License, version 3](LICENSE.txt).
