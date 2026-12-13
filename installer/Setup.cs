using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Security.AccessControl;
using System.Security.Cryptography;
using System.Security.Principal;
using System.Text;
using System.Threading;
using System.Windows.Forms;
using Microsoft.Win32;
using Microsoft.Win32.SafeHandles;

[assembly: AssemblyVersion(Setup.Version + ".0")]
[assembly: AssemblyFileVersion(Setup.Version + ".0")]
[assembly: DefaultDllImportSearchPaths(DllImportSearchPath.System32)]

internal static class Setup
{
    private const string Title = "Amnezia Live";
    private const string ServiceName = "AmneziaLiveRoutes";
    private const string ServiceExe = ServiceName + ".exe";
    private const string EditorExe = "AmneziaLive.exe";
    private const string SetupExe = "AmneziaLiveSetup.exe";
    internal const string Version = "1.4.1";
    private const string UpgradeVersion = "1.4.0";
    private const string UninstallParent = @"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall";
    private const string ManifestName = ".amnezia-live-manifest";
    private const string PayloadName = "AmneziaLive.Payload.zip";
    private const string CompanionName = "AmneziaLive.Uninstall.exe";
    private static readonly SecurityIdentifier Administrators = new SecurityIdentifier(WellKnownSidType.BuiltinAdministratorsSid, null);
    private static readonly SecurityIdentifier SystemAccount = new SecurityIdentifier(WellKnownSidType.LocalSystemSid, null);
    private static readonly SecurityIdentifier Users = new SecurityIdentifier(WellKnownSidType.BuiltinUsersSid, null);

    private enum Result
    {
        Success = 0,
        Usage = 2,
        Elevation = 3,
        Owner = 4,
        Conflict = 5,
        Payload = 6,
        Files = 7,
        Service = 8,
        Start = 9,
        Cleanup = 10,
        Reboot = 3010
    }

    private sealed class SetupException : Exception
    {
        internal readonly Result Result;

        internal SetupException(Result result, string message) : base(message)
        {
            Result = result;
        }
    }

    private sealed class Payload
    {
        internal readonly Dictionary<string, ZipArchiveEntry> Files = new Dictionary<string, ZipArchiveEntry>(StringComparer.OrdinalIgnoreCase);
        internal readonly List<string> Directories = new List<string>();
    }

    [STAThread]
    private static int Main(string[] args)
    {
        bool quiet = Array.IndexOf(args, "--quiet") >= 0;
        bool uninstall = false;
        bool quietSeen = false;
        string expectedOwner = null;
        bool reboot = false;
        try
        {
            for (int i = 0; i < args.Length; i++)
            {
                if (args[i] == "--quiet" && !quietSeen)
                    quietSeen = true;
                else if (args[i] == "--uninstall" && !uninstall)
                    uninstall = true;
                else if (args[i] == "--elevated-owner" && expectedOwner == null && i + 1 < args.Length)
                    expectedOwner = args[++i];
                else
                    throw new SetupException(Result.Usage, "Допустимые параметры: [--uninstall] [--quiet].");
            }
#if UNINSTALL_ONLY
            uninstall = true;
#endif

            using (WindowsIdentity identity = WindowsIdentity.GetCurrent())
            {
                string owner = identity.User.Value;
                bool elevated = new WindowsPrincipal(identity).IsInRole(WindowsBuiltInRole.Administrator);
                if (expectedOwner != null && (!elevated || !String.Equals(expectedOwner, owner, StringComparison.Ordinal)))
                    throw new SetupException(Result.Owner, "Подтвердите запрос UAC под той же учётной записью Windows.");
                if (!elevated)
                    return Elevate(quiet, uninstall, owner);

                using (var mutex = new Mutex(false, @"Global\AmneziaLiveSetup.d0c2c537-da89-4700-8d62-2cd0fe77bd01"))
                {
                    bool acquired;
                    try { acquired = mutex.WaitOne(0); }
                    catch (AbandonedMutexException) { acquired = true; }
                    if (!acquired)
                        throw new SetupException(Result.Conflict, "Установка или удаление Amnezia Live уже выполняется.");
                    try { reboot = Run(uninstall, identity); }
                    finally { mutex.ReleaseMutex(); }
                }
            }

            if (!quiet)
                MessageBox.Show(uninstall ? (reboot ? "Amnezia Live удалена. Перезагрузите Windows для завершения удаления файлов." :
                    "Amnezia Live удалена.") : "Amnezia Live установлена. Служба маршрутов запущена.",
                    Title, MessageBoxButtons.OK, MessageBoxIcon.Information);
            return (int)(reboot ? Result.Reboot : Result.Success);
        }
        catch (Exception error)
        {
            var setupError = error as SetupException;
            Result result = setupError == null ? Result.Files : setupError.Result;
            if (!quiet)
                MessageBox.Show(error.Message + Environment.NewLine + "Код: " + (int)result,
                    Title, MessageBoxButtons.OK, MessageBoxIcon.Error);
            return (int)result;
        }
    }

    private static int Elevate(bool quiet, bool uninstall, string owner)
    {
        string args = (uninstall ? "--uninstall " : "") + (quiet ? "--quiet " : "") + "--elevated-owner " + owner;
        var start = new ProcessStartInfo(Assembly.GetExecutingAssembly().Location, args)
        {
            Verb = "runas",
            UseShellExecute = true
        };
        try
        {
            using (Process child = Process.Start(start))
            {
                if (child == null)
                    throw new SetupException(Result.Elevation, "Не удалось запустить установщик с правами администратора.");
                child.WaitForExit();
                return child.ExitCode;
            }
        }
        catch (Win32Exception error)
        {
            throw new SetupException(Result.Elevation, "Не удалось получить права администратора. " + error.Message);
        }
    }

    private static bool Run(bool uninstall, WindowsIdentity identity)
    {
        string root = Path.Combine(ProgramFiles(), Title);
        CheckPath(Path.GetDirectoryName(root), true, false);
        string image = "\"" + Path.Combine(root, ServiceExe) + "\" " + identity.User.Value;
        if (uninstall)
        {
            using (ServiceHandle manager = Native.OpenSCManager(null, null, 1u))
            {
                if (manager.IsInvalid)
                    throw ServiceError(Result.Service, "Не удалось открыть диспетчер служб");
                using (var integration = new Integration(root, identity))
                    return Uninstall(manager, root, image, integration);
            }
        }
        using (Stream resource = Assembly.GetExecutingAssembly().GetManifestResourceStream(PayloadName))
        {
            if (resource == null || Hash(resource) != PayloadDigest.Sha256)
                throw new SetupException(Result.Payload, "Не совпадает контрольная сумма архива установщика.");
            resource.Position = 0;
            try
            {
                using (var archive = new ZipArchive(resource, ZipArchiveMode.Read))
                {
                    Payload payload = ReadPayload(archive, root);
                    using (ServiceHandle manager = Native.OpenSCManager(null, null, 3u))
                    {
                        if (manager.IsInvalid)
                            throw ServiceError(Result.Service, "Не удалось открыть диспетчер служб");
                        using (var integration = new Integration(root, identity))
                        {
                            if (CheckPath(root, true, true))
                            {
                                using (RegistryKey registration = integration.OpenUpgradeRegistration(true))
                                    Upgrade(manager, root, image, payload, integration, registration);
                            }
                            else
                                Install(manager, root, image, payload, integration);
                            return false;
                        }
                    }
                }
            }
            catch (InvalidDataException error)
            {
                throw new SetupException(Result.Payload, "Повреждён архив установщика. " + error.Message);
            }
        }
    }

    private static string ProgramFiles()
    {
        return KnownFolder("6D809377-6AF0-444B-8957-A3773F02200E");
    }

    private static string KnownFolder(string id)
    {
        Guid folder = new Guid(id);
        IntPtr path;
        int status = Native.SHGetKnownFolderPath(ref folder, 0, IntPtr.Zero, out path);
        try
        {
            Marshal.ThrowExceptionForHR(status);
            return Path.GetFullPath(Marshal.PtrToStringUni(path));
        }
        finally { Marshal.FreeCoTaskMem(path); }
    }

    private static string Hash(Stream stream)
    {
        using (var digest = SHA256.Create())
            return BitConverter.ToString(digest.ComputeHash(stream)).Replace("-", "");
    }

    private static string HashFile(string path)
    {
        using (Stream stream = File.OpenRead(path))
            return Hash(stream);
    }

    private static bool IsDigest(string value)
    {
        return value != null && value.Length == 64 && value.Trim("0123456789ABCDEF".ToCharArray()).Length == 0;
    }

    private static Payload ReadPayload(ZipArchive archive, string root)
    {
        var payload = new Payload();
        var directories = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        var entries = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        foreach (ZipArchiveEntry entry in archive.Entries)
        {
            string raw = entry.FullName.Replace('\\', '/');
            bool directory = raw.EndsWith("/", StringComparison.Ordinal);
            string[] parts = (directory ? raw.Substring(0, raw.Length - 1) : raw).Split('/');
            string relative = "";
            for (int i = 0; i < parts.Length; i++)
            {
                string part = parts[i];
                ValidatePart(part);
                relative = relative.Length == 0 ? part : relative + "\\" + part;
                if (directory || i < parts.Length - 1)
                {
                    string previous;
                    if (payload.Files.ContainsKey(relative) ||
                        (directories.TryGetValue(relative, out previous) && !String.Equals(relative, previous, StringComparison.Ordinal)))
                        throw new SetupException(Result.Payload, "В архиве пересекаются пути: " + entry.FullName);
                    if (!directories.ContainsKey(relative))
                    {
                        directories.Add(relative, relative);
                        payload.Directories.Add(relative);
                    }
                }
            }
            string absolute = Path.GetFullPath(Path.Combine(root, relative));
            if (!absolute.StartsWith(root + "\\", StringComparison.OrdinalIgnoreCase) ||
                IsReserved(parts[0]) || !entries.Add(relative))
                throw new SetupException(Result.Payload, "Недопустимый или повторяющийся путь в архиве: " + entry.FullName);
            if (!directory)
            {
                if (directories.ContainsKey(relative))
                    throw new SetupException(Result.Payload, "Файл и папка имеют одинаковый путь: " + entry.FullName);
                payload.Files.Add(relative, entry);
            }
        }
        if (!payload.Files.ContainsKey(EditorExe) || !payload.Files.ContainsKey(ServiceExe) ||
            !directories.ContainsKey("_internal"))
            throw new SetupException(Result.Payload, "В архиве отсутствуют AmneziaLive.exe, AmneziaLiveRoutes.exe или _internal.");
        return payload;
    }

    private static bool IsReserved(string part)
    {
        return String.Equals(part, ManifestName, StringComparison.OrdinalIgnoreCase) ||
            String.Equals(part, SetupExe, StringComparison.OrdinalIgnoreCase);
    }

    private static void ValidatePart(string part)
    {
        string device = part.Split('.')[0].TrimEnd(' ').ToUpperInvariant();
        bool reserved = device == "CON" || device == "PRN" || device == "AUX" || device == "NUL" ||
            device == "CONIN$" || device == "CONOUT$" ||
            (device.Length == 4 && (device.StartsWith("COM", StringComparison.Ordinal) || device.StartsWith("LPT", StringComparison.Ordinal)) &&
                "123456789¹²³".IndexOf(device[3]) >= 0);
        if (part.Length == 0 || part.EndsWith(".", StringComparison.Ordinal) || part.EndsWith(" ", StringComparison.Ordinal) ||
            part.IndexOfAny(Path.GetInvalidFileNameChars()) >= 0 || reserved)
            throw new SetupException(Result.Payload, "Недопустимый компонент пути в архиве: " + part);
    }

    private static bool CheckPath(string path, bool directory, bool allowMissing)
    {
        string parent = Path.GetDirectoryName(path);
        if (parent != null && !CheckPath(parent, true, allowMissing))
            return false;
        FileAttributes attributes;
        try { attributes = File.GetAttributes(path); }
        catch (FileNotFoundException) { if (allowMissing) return false; throw; }
        catch (DirectoryNotFoundException) { if (allowMissing) return false; throw; }
        if ((attributes & FileAttributes.ReparsePoint) != 0 || ((attributes & FileAttributes.Directory) != 0) != directory)
            throw new SetupException(Result.Conflict, "Неподходящий тип пути: " + path);
        return true;
    }

    private static DirectorySecurity ProtectedDirectory()
    {
        var acl = new DirectorySecurity();
        acl.SetOwner(Administrators);
        acl.SetAccessRuleProtection(true, false);
        AddAccess(acl, Administrators, FileSystemRights.FullControl);
        AddAccess(acl, SystemAccount, FileSystemRights.FullControl);
        AddAccess(acl, Users, FileSystemRights.ReadAndExecute);
        return acl;
    }

    private static void AddAccess(DirectorySecurity acl, SecurityIdentifier account, FileSystemRights rights)
    {
        acl.AddAccessRule(new FileSystemAccessRule(account, rights, InheritanceFlags.ContainerInherit | InheritanceFlags.ObjectInherit,
            PropagationFlags.None, AccessControlType.Allow));
    }

    private static void VerifyDirectory(string root)
    {
        CheckPath(root, true, false);
        DirectorySecurity actual = Directory.GetAccessControl(root, AccessControlSections.Access | AccessControlSections.Owner);
        var expected = new RawSecurityDescriptor(ProtectedDirectory().GetSecurityDescriptorBinaryForm(), 0);
        var observed = new RawSecurityDescriptor(actual.GetSecurityDescriptorBinaryForm(), 0);
        if (!actual.AreAccessRulesProtected || !Administrators.Equals(observed.Owner) ||
            observed.DiscretionaryAcl == null || !SameAcl(expected.DiscretionaryAcl, observed.DiscretionaryAcl))
            throw new SetupException(Result.Conflict, "Разрешения папки установки изменены: " + root);
    }

    private static bool SameAcl(RawAcl expected, RawAcl observed)
    {
        if (expected.BinaryLength != observed.BinaryLength)
            return false;
        var first = new byte[expected.BinaryLength];
        var second = new byte[observed.BinaryLength];
        expected.GetBinaryForm(first, 0);
        observed.GetBinaryForm(second, 0);
        return System.Collections.StructuralComparisons.StructuralEqualityComparer.Equals(first, second);
    }

    private static void CreateRoot(string root)
    {
        byte[] descriptor = ProtectedDirectory().GetSecurityDescriptorBinaryForm();
        var pinned = GCHandle.Alloc(descriptor, GCHandleType.Pinned);
        try
        {
            var attributes = new Native.SecurityAttributes
            {
                Length = Marshal.SizeOf(typeof(Native.SecurityAttributes)),
                Descriptor = pinned.AddrOfPinnedObject()
            };
            if (!Native.CreateDirectory(root, ref attributes))
                throw new SetupException(Result.Files, "Не удалось создать защищённую папку установки. " +
                    new Win32Exception(Marshal.GetLastWin32Error()).Message);
        }
        finally { pinned.Free(); }
    }

    private static void CreateManagedDirectory(string path)
    {
        Directory.CreateDirectory(path, ProtectedDirectory());
    }

    private static FileStream CreateManagedFile(string path)
    {
        var acl = new FileSecurity();
        acl.SetOwner(Administrators);
        acl.SetAccessRuleProtection(true, false);
        acl.AddAccessRule(new FileSystemAccessRule(Administrators, FileSystemRights.FullControl, AccessControlType.Allow));
        acl.AddAccessRule(new FileSystemAccessRule(SystemAccount, FileSystemRights.FullControl, AccessControlType.Allow));
        acl.AddAccessRule(new FileSystemAccessRule(Users, FileSystemRights.ReadAndExecute, AccessControlType.Allow));
        return new FileStream(path, FileMode.CreateNew, FileSystemRights.Write, FileShare.None, 4096, FileOptions.None, acl);
    }

    private sealed class Integration : IDisposable
    {
        private const string UnownedShortcut = "";
        private readonly string root;
        private readonly string owner;
        private readonly IntPtr token;
        private readonly string command;

        internal Integration(string root, WindowsIdentity identity)
        {
            this.root = root;
            owner = identity.User.Value;
            command = "\"" + Path.Combine(root, SetupExe) + "\" --uninstall";
            // The Programs folder is user-controlled. Its filesystem operations run
            // with a restricted copy of the account token, including direct UAC launches.
            if (!Native.CreateRestrictedToken(identity.Token, 5, 0, IntPtr.Zero, 0, IntPtr.Zero, 0, IntPtr.Zero, out token))
                throw ServiceError(Result.Owner, "Не удалось ограничить права для работы с меню «Пуск»");
        }

        public void Dispose()
        {
            Native.CloseHandle(token);
        }

        private static RegistryKey OpenParent(bool writable)
        {
            using (RegistryKey machine = RegistryKey.OpenBaseKey(RegistryHive.LocalMachine, RegistryView.Registry64))
            {
                RegistryKey key = machine.OpenSubKey(UninstallParent, writable);
                if (key == null)
                    throw new SetupException(Result.Files, "Не удалось открыть раздел приложений Windows.");
                return key;
            }
        }

        internal void RequireUnregistered()
        {
            using (RegistryKey parent = OpenParent(false))
            using (RegistryKey key = parent.OpenSubKey(ServiceName))
            {
                if (key != null)
                    throw new SetupException(Result.Conflict, "В списке приложений Windows уже есть запись Amnezia Live.");
            }
        }

        internal RegistryKey OpenUpgradeRegistration(bool writable)
        {
            using (RegistryKey parent = OpenParent(writable))
                return parent.OpenSubKey(ServiceName, writable);
        }

        internal void RequireShortcutVacant()
        {
            using (WindowsIdentity.Impersonate(token))
            {
                if (CheckPath(ShortcutPath(), false, true))
                    throw new SetupException(Result.Conflict, "В меню «Пуск» уже есть ярлык с именем Amnezia Live.");
            }
        }

        private string ShortcutPath()
        {
            string programs = KnownFolder("A77F5D77-2E2B-44C3-A6A2-ABA601054A51");
            CheckPath(programs, true, false);
            return Path.Combine(programs, Title + ".lnk");
        }

        private byte[] ShortcutBytes(string staging)
        {
            // COM writes only to protected staging. Copy the serialized link with
            // CreateNew under the restricted token so an existing link is preserved.
            string temp = Path.Combine(staging, "shortcut.lnk");
            Guid shellLink = new Guid("00021401-0000-0000-C000-000000000046");
            Guid factoryId = typeof(Native.ClassFactory).GUID;
            Native.ClassFactory factory;
            // Get the class directly from the System32 server instead of consulting COM registration.
            Marshal.ThrowExceptionForHR(Native.ShellGetClassObject(ref shellLink, ref factoryId, out factory));
            try
            {
                Guid linkId = typeof(Native.ShellLink).GUID;
                object link;
                factory.CreateInstance(IntPtr.Zero, ref linkId, out link);
                try
                {
                    var shell = (Native.ShellLink)link;
                    shell.SetPath(Path.Combine(root, EditorExe));
                    shell.SetWorkingDirectory(root);
                    ((System.Runtime.InteropServices.ComTypes.IPersistFile)link).Save(temp, false);
                    return File.ReadAllBytes(temp);
                }
                finally { Marshal.FinalReleaseComObject(link); }
            }
            finally
            {
                Marshal.FinalReleaseComObject(factory);
                RemoveFile(temp);
            }
        }

        private bool ExistingShortcut(string path, bool preserveExisting)
        {
            try { return CheckPath(path, false, true); }
            catch (SetupException error)
            {
                if (preserveExisting && error.Result == Result.Conflict)
                    return true;
                throw;
            }
        }

        private string AddShortcut(string staging, bool preserveExisting)
        {
            using (WindowsIdentity.Impersonate(token))
            {
                if (ExistingShortcut(ShortcutPath(), preserveExisting))
                {
                    if (preserveExisting)
                        return UnownedShortcut;
                    throw new SetupException(Result.Conflict, "В меню «Пуск» уже есть ярлык с именем Amnezia Live.");
                }
            }
            byte[] buffer = ShortcutBytes(staging);
            using (WindowsIdentity.Impersonate(token))
            {
                string shortcut = ShortcutPath();
                if (ExistingShortcut(shortcut, preserveExisting))
                {
                    if (preserveExisting)
                        return UnownedShortcut;
                    throw new SetupException(Result.Conflict, "В меню «Пуск» уже есть ярлык с именем Amnezia Live.");
                }
                bool created = false;
                try
                {
                    using (var output = new FileStream(shortcut, FileMode.CreateNew, FileAccess.Write, FileShare.None))
                    {
                        created = true;
                        output.Write(buffer, 0, buffer.Length);
                    }
                }
                catch
                {
                    if (created)
                        RemoveFile(shortcut);
                    throw;
                }
            }
            using (var stream = new MemoryStream(buffer))
                return Hash(stream);
        }

        internal void Register(string staging, bool preserveExisting, bool createShortcut = true)
        {
            string fingerprint = createShortcut ? AddShortcut(staging, preserveExisting) : UnownedShortcut;
            try
            {
                using (RegistryKey parent = OpenParent(true))
                {
                    RequireUnregistered();
                    using (RegistryKey key = parent.CreateSubKey(ServiceName))
                    {
                        try
                        {
                            key.SetValue("DisplayName", Title);
                            key.SetValue("DisplayVersion", Version);
                            key.SetValue("DisplayIcon", Path.Combine(root, EditorExe));
                            key.SetValue("InstallLocation", root);
                            key.SetValue("UninstallString", command);
                            key.SetValue("QuietUninstallString", command + " --quiet");
                            key.SetValue("NoModify", 1, RegistryValueKind.DWord);
                            key.SetValue("NoRepair", 1, RegistryValueKind.DWord);
                            key.SetValue("OwnerSid", owner);
                            key.SetValue("ShortcutSha256", fingerprint);
                            key.SetValue("ManifestSha256", HashFile(Path.Combine(root, ManifestName)));
                            key.SetValue("UninstallerSha256", HashFile(Path.Combine(root, SetupExe)));
                        }
                        catch
                        {
                            key.Close();
                            parent.DeleteSubKey(ServiceName, false);
                            throw;
                        }
                    }
                }
            }
            catch
            {
                RemoveShortcut(fingerprint);
                throw;
            }
        }

        private static string ReadDigest(RegistryKey key, string name)
        {
            string digest = key.GetValue(name) as string;
            if (!IsDigest(digest))
                throw new SetupException(Result.Conflict, "Отсутствует контрольная сумма в записи Amnezia Live: " + name);
            return digest;
        }

        private static string ReadShortcutDigest(RegistryKey key)
        {
            return String.Equals(key.GetValue("ShortcutSha256") as string, UnownedShortcut, StringComparison.Ordinal) ?
                UnownedShortcut : ReadDigest(key, "ShortcutSha256");
        }

        private void VerifyRegistration(RegistryKey key)
        {
            if (key == null || key.SubKeyCount != 0 ||
                !String.Equals(key.GetValue("OwnerSid") as string, owner, StringComparison.Ordinal) ||
                !String.Equals(key.GetValue("UninstallString") as string, command, StringComparison.Ordinal) ||
                !String.Equals(key.GetValue("InstallLocation") as string, root, StringComparison.Ordinal) ||
                !String.Equals(key.GetValue("DisplayVersion") as string, Version, StringComparison.Ordinal))
                throw new SetupException(Result.Conflict, "Запись Amnezia Live в списке приложений Windows не совпадает с установкой.");
        }

        private static string ReadUpgradeValue(RegistryKey key, string name)
        {
            string value = key.GetValue(name, null, RegistryValueOptions.DoNotExpandEnvironmentNames) as string;
            if (value == null || key.GetValueKind(name) != RegistryValueKind.String)
                throw new SetupException(Result.Conflict, "Не совпадает параметр записи Amnezia Live: " + name);
            return value;
        }

        internal UpgradeRegistration ReadUpgradeRegistration(RegistryKey key)
        {
            var acl = key.GetAccessControl(AccessControlSections.Access | AccessControlSections.Owner);
            if (!IsProtectedRegistration(new RawSecurityDescriptor(acl.GetSecurityDescriptorBinaryForm(), 0)) ||
                key.SubKeyCount != 0 ||
                ReadUpgradeValue(key, "OwnerSid") != owner || ReadUpgradeValue(key, "InstallLocation") != root ||
                ReadUpgradeValue(key, "UninstallString") != command ||
                ReadUpgradeValue(key, "QuietUninstallString") != command + " --quiet")
                throw new SetupException(Result.Conflict, "Запись Amnezia Live в списке приложений Windows не совпадает с установкой.");

            return new UpgradeRegistration(ReadUpgradeValue(key, "DisplayVersion"),
                ReadUpgradeValue(key, "ManifestSha256"), ReadUpgradeValue(key, "UninstallerSha256"),
                ReadUpgradeValue(key, "ShortcutSha256"));
        }

        internal void VerifyRegistration()
        {
            using (RegistryKey parent = OpenParent(true))
            using (RegistryKey key = parent.OpenSubKey(ServiceName))
            {
                VerifyRegistration(key);
                foreach (var entry in new[] { Tuple.Create(ManifestName, "ManifestSha256"), Tuple.Create(SetupExe, "UninstallerSha256") })
                {
                    string path = Path.Combine(root, entry.Item1);
                    VerifyManaged(path, false);
                    if (HashFile(path) != ReadDigest(key, entry.Item2))
                        throw new SetupException(Result.Conflict, "Изменён защищённый файл установки: " + path);
                }
                ReadShortcutDigest(key);
            }
        }

        internal void RemoveShortcut(string digest)
        {
            if (digest == UnownedShortcut)
                return;
            using (WindowsIdentity.Impersonate(token))
            {
                string path;
                try
                {
                    path = ShortcutPath();
                    if (!CheckPath(path, false, true))
                        return;
                }
                catch (DirectoryNotFoundException) { return; }
                catch (SetupException error)
                {
                    if (error.Result == Result.Conflict)
                        return;
                    throw;
                }
                using (Stream input = File.OpenRead(path))
                {
                    // Preserve the user's replacement shortcut, including very large files.
                    if (input.Length > 65536 || Hash(input) != digest)
                        return;
                }
                RemoveFile(path);
            }
        }

        internal string Unregister()
        {
            using (RegistryKey parent = OpenParent(true))
            {
                string digest;
                using (RegistryKey key = parent.OpenSubKey(ServiceName))
                {
                    VerifyRegistration(key);
                    digest = ReadShortcutDigest(key);
                }
                parent.DeleteSubKey(ServiceName, true);
                return digest;
            }
        }
    }

    private static bool IsProtectedRegistration(RawSecurityDescriptor descriptor)
    {
        if ((!Administrators.Equals(descriptor.Owner) && !SystemAccount.Equals(descriptor.Owner)) ||
            descriptor.DiscretionaryAcl == null)
            return false;

        foreach (GenericAce ace in descriptor.DiscretionaryAcl)
        {
            var rule = ace as CommonAce;
            if (rule == null || rule.IsCallback)
                return false;
            if ((rule.AceFlags & AceFlags.InheritOnly) != 0)
                continue;
            if (rule.AceQualifier == AceQualifier.AccessDenied)
                continue;
            if (rule.AceQualifier != AceQualifier.AccessAllowed)
                return false;
            if (Administrators.Equals(rule.SecurityIdentifier) || SystemAccount.Equals(rule.SecurityIdentifier) ||
                (rule.AccessMask & ~(int)RegistryRights.ReadKey) == 0)
                continue;
            // Older setups inherit the Windows Uninstall key ACL, including this
            // compatibility ACE. The installed files must also be protected and verified.
            if (rule.AceFlags == AceFlags.Inherited && rule.SecurityIdentifier.Value == "S-1-5-13" &&
                (rule.AccessMask & ~0x3001F) == 0)
                continue;
            return false;
        }
        return true;
    }

    private sealed class UpgradeRegistration
    {
        internal readonly string ManifestHash, UninstallerHash, ShortcutHash;

        internal UpgradeRegistration(string version, string manifestHash, string uninstallerHash, string shortcutHash)
        {
            if (version != UpgradeVersion || !IsDigest(manifestHash) || !IsDigest(uninstallerHash) ||
                (shortcutHash != "" && !IsDigest(shortcutHash)))
                throw new SetupException(Result.Conflict, "Зарегистрированная версия Amnezia Live не подходит для обновления.");
            ManifestHash = manifestHash;
            UninstallerHash = uninstallerHash;
            ShortcutHash = shortcutHash;
        }
    }

    private static void CheckFlushResult(int status)
    {
        // RegistryKey.Flush on .NET Framework discards the native status code.
        if (status != 0)
            throw new SetupException(Result.Files, "Не удалось сохранить запись Amnezia Live: " +
                new Win32Exception(status).Message);
    }

    private static void CommitUpgradeRegistration(Action<string, string> write, Action flush, string[] previous,
        string[] updated, List<string> errors)
    {
        string[] names = { "ManifestSha256", "UninstallerSha256", "DisplayVersion" };
        int index = 0;
        try
        {
            for (; index < names.Length; index++)
                write(names[index], updated[index]);
            flush();
        }
        catch
        {
            // Restore the attempted value as well in case the error followed the write.
            for (int i = Math.Min(index, names.Length - 1); i >= 0; i--)
                AttemptRollback(errors, "Не удалось восстановить параметр " + names[i],
                    () => write(names[i], previous[i]));
            AttemptRollback(errors, "Не удалось сохранить прежнюю версию записи", flush);
            throw;
        }
    }

    private sealed class Inventory
    {
        internal readonly List<string> Files = new List<string>();
        internal readonly List<string> Directories = new List<string>();
        internal readonly Dictionary<string, string> Hashes = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
    }

    private static Inventory ReadInstalled(string root, bool withHashes)
    {
        VerifyDirectory(root);
        string manifest = Path.Combine(root, ManifestName);
        VerifyManaged(manifest, false);
        if (new FileInfo(manifest).Length > 1024 * 1024)
            throw new SetupException(Result.Conflict, "Список файлов установленной версии слишком большой.");
        Inventory inventory = ParseInstalled(File.ReadAllLines(manifest, new UTF8Encoding(false, true)), withHashes);
        VerifyInventory(root, inventory);
        return inventory;
    }

    private static void VerifyInventory(string root, Inventory inventory)
    {
        foreach (string directory in inventory.Directories)
            VerifyManaged(Path.Combine(root, directory), true);
        foreach (string file in inventory.Files)
            VerifyManaged(Path.Combine(root, file), false);
    }

    private static void VerifyInstalledHashes(string root, Inventory inventory)
    {
        foreach (var item in inventory.Hashes)
        {
            string path = Path.Combine(root, item.Key);
            if (HashFile(path) != item.Value)
                throw new SetupException(Result.Conflict, "Установленный файл изменён: " + path);
        }
    }

    private static Inventory ReadRegisteredUpgrade(string root, UpgradeRegistration registration)
    {
        VerifyDirectory(root);
        string manifest = Path.Combine(root, ManifestName);
        VerifyManaged(manifest, false);
        Inventory inventory;
        using (Stream input = File.OpenRead(manifest))
            inventory = ParseRegisteredManifest(input, registration.ManifestHash);
        VerifyInventory(root, inventory);
        VerifyInstalledHashes(root, inventory);

        string uninstaller = Path.Combine(root, SetupExe);
        VerifyManaged(uninstaller, false);
        if (HashFile(uninstaller) != registration.UninstallerHash)
            throw new SetupException(Result.Conflict, "Изменён защищённый файл установки: " + uninstaller);
        inventory.Files.Add(SetupExe);
        return inventory;
    }

    private static Inventory ParseRegisteredManifest(Stream input, string digest)
    {
        if (input.Length > 1024 * 1024 || Hash(input) != digest)
            throw new SetupException(Result.Conflict, "Изменён защищённый список файлов установленной версии.");
        input.Position = 0;
        var lines = new List<string>();
        using (var reader = new StreamReader(input, new UTF8Encoding(false, true), true, 4096, true))
        {
            string line;
            while ((line = reader.ReadLine()) != null)
                lines.Add(line);
        }
        return ParseInventory(lines.ToArray(), true);
    }

    private static Inventory ParseInstalled(string[] lines, bool withHashes)
    {
        if (withHashes && (lines.Length == 0 || lines[0] != PayloadDigest.Sha256))
            throw new SetupException(Result.Conflict, "Список файлов установленной версии повреждён.");
        return ParseInventory(lines, withHashes);
    }

    private static Inventory ParseInventory(string[] lines, bool withHashes)
    {
        var inventory = new Inventory();
        var seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        var directories = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        if (lines.Length < 3 || !IsDigest(lines[0]))
            throw new SetupException(Result.Conflict, "Список файлов установленной версии повреждён.");

        for (int i = 1; i < lines.Length; i++)
        {
            string[] fields = lines[i].Split('\t');
            bool directory = withHashes && fields.Length == 1 && fields[0].EndsWith("\\", StringComparison.Ordinal);
            if ((!withHashes && fields.Length != 1) ||
                (withHashes && !directory && (fields.Length != 2 || !IsDigest(fields[1]))))
                throw new SetupException(Result.Conflict, "Недопустимая строка в списке файлов установки.");
            string name = directory ? fields[0].Substring(0, fields[0].Length - 1) : fields[0];
            string[] parts = name.Split('\\');
            if (IsReserved(parts[0]) || (!directory && !seen.Add(name)))
                throw new SetupException(Result.Conflict, "Недопустимый путь в списке файлов установки.");
            string relative = "";
            for (int j = 0; j < parts.Length; j++)
            {
                ValidatePart(parts[j]);
                relative = Path.Combine(relative, parts[j]);
                if ((directory || j < parts.Length - 1) && directories.Add(relative))
                    inventory.Directories.Add(relative);
            }
            if (!directory)
            {
                inventory.Files.Add(relative);
                if (withHashes)
                    inventory.Hashes.Add(relative, fields[1]);
            }
        }
        if (!seen.Contains(EditorExe) || !seen.Contains(ServiceExe) || !directories.Contains("_internal"))
            throw new SetupException(Result.Conflict, "В списке файлов установки отсутствуют обязательные компоненты.");
        if (seen.Overlaps(directories))
            throw new SetupException(Result.Conflict, "В списке файлов установки пересекаются пути файлов и папок.");
        inventory.Files.Add(ManifestName);
        return inventory;
    }

    private static void VerifyManaged(string path, bool directory)
    {
        CheckPath(path, directory, false);
        // Reject 8.3 aliases. A line in the manifest must name the actual directory entry.
        string parent = Path.GetDirectoryName(path);
        bool found = false;
        foreach (string entry in Directory.EnumerateFileSystemEntries(parent, Path.GetFileName(path)))
        {
            if (String.Equals(entry, path, StringComparison.OrdinalIgnoreCase))
            {
                found = true;
                break;
            }
        }
        if (!found)
            throw new SetupException(Result.Conflict, "Путь в списке файлов не совпадает с именем на диске: " + path);

        const AccessControlSections sections = AccessControlSections.Access | AccessControlSections.Owner;
        FileSystemSecurity acl = directory ? (FileSystemSecurity)Directory.GetAccessControl(path, sections) :
            File.GetAccessControl(path, sections);
        var descriptor = new RawSecurityDescriptor(acl.GetSecurityDescriptorBinaryForm(), 0);
        if ((!Administrators.Equals(descriptor.Owner) && !SystemAccount.Equals(descriptor.Owner)) ||
            descriptor.DiscretionaryAcl == null)
            throw new SetupException(Result.Conflict, "Не подтверждена защита установленного файла: " + path);

        foreach (GenericAce ace in descriptor.DiscretionaryAcl)
        {
            var rule = ace as CommonAce;
            if (rule == null || rule.IsCallback || rule.AceQualifier != AceQualifier.AccessAllowed ||
                (!Administrators.Equals(rule.SecurityIdentifier) && !SystemAccount.Equals(rule.SecurityIdentifier) &&
                 (!Users.Equals(rule.SecurityIdentifier) ||
                  (rule.AccessMask & ~(int)(FileSystemRights.ReadAndExecute | FileSystemRights.Synchronize)) != 0)))
                throw new SetupException(Result.Conflict, "Изменены разрешения установленного файла: " + path);
        }
    }

    private sealed class Staging
    {
        internal readonly string Root, New, Old;
        internal readonly List<string> NewFiles = new List<string>();
        internal readonly List<string> NewDirectories = new List<string>();
        internal readonly List<string> OldDirectories = new List<string>();

        internal Staging(string root)
        {
            Root = Path.Combine(Path.GetDirectoryName(root), ".amnezia-live-setup-" + Guid.NewGuid().ToString("N"));
            New = Path.Combine(Root, "new");
            Old = Path.Combine(Root, "old");
            CreateRoot(Root);
        }

        internal void Extract(Payload payload)
        {
            CreateManagedDirectory(New);
            foreach (string relative in payload.Directories)
            {
                CreateManagedDirectory(Path.Combine(New, relative));
                NewDirectories.Add(relative);
            }
            foreach (var item in payload.Files)
            {
                using (Stream input = item.Value.Open())
                using (var output = CreateManagedFile(Path.Combine(New, item.Key)))
                {
                    NewFiles.Add(item.Key);
                    input.CopyTo(output);
                }
            }
            using (var output = CreateManagedFile(Path.Combine(New, ManifestName)))
            using (var writer = new StreamWriter(output, new UTF8Encoding(false)))
            {
                NewFiles.Add(ManifestName);
                writer.WriteLine(PayloadDigest.Sha256);
                foreach (string directory in payload.Directories)
                    writer.WriteLine(directory + "\\");
                foreach (var item in payload.Files)
                    writer.WriteLine(item.Key + "\t" + HashFile(Path.Combine(New, item.Key)));
            }
            using (Stream input = Assembly.GetExecutingAssembly().GetManifestResourceStream(CompanionName))
            using (var output = CreateManagedFile(Path.Combine(New, SetupExe)))
            {
                NewFiles.Add(SetupExe);
                if (input == null)
                    throw new SetupException(Result.Payload, "В установщике отсутствует деинсталлятор.");
                input.CopyTo(output);
            }
        }

        internal void BackUp(string root, Inventory inventory, List<string> moved)
        {
            CreateManagedDirectory(Old);
            foreach (string relative in inventory.Directories)
            {
                CreateManagedDirectory(Path.Combine(Old, relative));
                OldDirectories.Add(relative);
            }
            // Move the editor last so its closed-image guard covers the other moves.
            foreach (string relative in inventory.Files)
            {
                if (!String.Equals(relative, EditorExe, StringComparison.OrdinalIgnoreCase))
                    MoveOut(root, relative, moved);
            }
            MoveOut(root, EditorExe, moved);
        }

        private void MoveOut(string root, string relative, List<string> moved)
        {
            MoveInstalledFile(Path.Combine(root, relative), Path.Combine(Old, relative));
            moved.Add(relative);
        }

        internal void Publish(string root, List<string> files, List<string> directories)
        {
            foreach (string relative in NewDirectories)
            {
                string path = Path.Combine(root, relative);
                if (!CheckPath(path, true, true))
                {
                    CreateManagedDirectory(path);
                    directories.Add(path);
                }
                VerifyManaged(path, true);
            }
            foreach (string relative in NewFiles)
            {
                string path = Path.Combine(root, relative);
                File.Move(Path.Combine(New, relative), path);
                files.Add(path);
            }
        }

        internal void Clean(List<string> retired)
        {
            foreach (string file in NewFiles)
                RemoveFile(Path.Combine(New, file));
            foreach (string file in retired)
                RemoveFile(Path.Combine(Old, file));
            for (int i = NewDirectories.Count - 1; i >= 0; i--)
                RemoveEmptyDirectory(Path.Combine(New, NewDirectories[i]));
            for (int i = OldDirectories.Count - 1; i >= 0; i--)
                RemoveEmptyDirectory(Path.Combine(Old, OldDirectories[i]));
            RemoveEmptyDirectory(New);
            RemoveEmptyDirectory(Old);
            RemoveEmptyDirectory(Root);
        }
    }

    private static void StartService(ServiceHandle service)
    {
        if (!Native.StartService(service, 0, IntPtr.Zero))
            throw ServiceError(Result.Start, "Не удалось запустить службу маршрутов");
        WaitFor(service, Native.Running, Result.Start);
    }

    private static void RemovePublished(List<string> files, List<string> directories)
    {
        foreach (string file in files)
            RemoveFile(file);
        for (int i = directories.Count - 1; i >= 0; i--)
            RemoveEmptyDirectory(directories[i]);
    }

    private static SetupException RollbackFailed(Exception primary, string rollback, string staging)
    {
        return new SetupException(Result.Cleanup, primary.Message + Environment.NewLine +
            "Откат не завершён: " + rollback + Environment.NewLine + staging);
    }

    private static bool AttemptRollback(List<string> errors, string action, Action attempt)
    {
        try
        {
            attempt();
            return true;
        }
        catch (Exception error)
        {
            errors.Add(action + ". " + error.Message);
            return false;
        }
    }

    private static bool RestoreFiles(Staging staging, string root, List<string> files, List<string> errors)
    {
        bool restored = true;
        foreach (string file in files)
        {
            restored &= AttemptRollback(errors, "Не удалось восстановить файл " + file,
                () => MoveInstalledFile(Path.Combine(staging.Old, file), Path.Combine(root, file)));
        }
        return restored;
    }

    private static void FinishRollback(Staging staging, List<string> files, List<string> errors, Exception primary)
    {
        if (errors.Count == 0)
            AttemptRollback(errors, "Не удалось очистить временную папку", () => staging.Clean(files));
        if (errors.Count != 0)
            throw RollbackFailed(primary, String.Join(Environment.NewLine, errors), staging.Root);
    }

    private static void Install(ServiceHandle manager, string root, string image, Payload payload, Integration integration)
    {
        using (ServiceHandle existing = OpenService(manager, Native.QueryConfig, true))
        {
            if (existing != null)
                throw new SetupException(Result.Conflict, "Служба маршрутов уже существует.");
        }
        integration.RequireUnregistered();
        integration.RequireShortcutVacant();
        var files = new List<string>();
        var directories = new List<string>();
        var staging = new Staging(root);
        ServiceHandle service = null;
        try
        {
            staging.Extract(payload);
            using (FileStream editor = LockEditor(staging.New))
            {
                CreateRoot(root);
                directories.Add(root);
                VerifyDirectory(root);
                staging.Publish(root, files, directories);
                service = Native.CreateService(manager, ServiceName, Title + " Routes",
                    Native.ChangeConfig | Native.Start | Native.Status | Native.Stop | Native.Delete,
                    Native.OwnProcess, Native.AutoStart, 1, image, null, IntPtr.Zero, null, null, null);
                if (service.IsInvalid)
                    throw ServiceError(Result.Service, "Не удалось зарегистрировать службу маршрутов");
                SetPrivileges(service);
                StartService(service);
                integration.Register(staging.Root, false);
            }
        }
        catch (Exception primary)
        {
            try
            {
                if (service != null && !service.IsInvalid)
                {
                    StopService(service);
                    DeleteService(service);
                }
                RemovePublished(files, directories);
                staging.Clean(new List<string>());
            }
            catch (Exception rollback) { throw RollbackFailed(primary, rollback.Message, staging.Root); }
            throw;
        }
        finally
        {
            if (service != null)
                service.Dispose();
        }
        staging.Clean(new List<string>());
    }

    private static void RequireIdle(string root)
    {
        string installed = Path.Combine(root, EditorExe);
        var editors = Process.GetProcessesByName(Path.GetFileNameWithoutExtension(EditorExe));
        try
        {
            foreach (Process editor in editors)
            {
                using (SafeProcessHandle process = Native.OpenProcess(0x1000, false, editor.Id))
                {
                    if (process.IsInvalid)
                    {
                        int openError = Marshal.GetLastWin32Error();
                        if (openError == 87) // The process exited after enumeration.
                            continue;
                        throw ServiceError(Result.Conflict, "Не удалось проверить запущенный редактор Amnezia Live", openError);
                    }
                    var image = new StringBuilder(32768);
                    int capacity = image.Capacity;
                    if (!Native.QueryFullProcessImageName(process, 0, image, ref capacity))
                        throw ServiceError(Result.Conflict, "Не удалось определить путь запущенного редактора Amnezia Live");
                    if (String.Equals(image.ToString(), installed, StringComparison.OrdinalIgnoreCase))
                        throw new SetupException(Result.Conflict, "Закройте установленный редактор Amnezia Live во всех сеансах Windows.");
                }
            }
        }
        finally
        {
            foreach (Process editor in editors)
                editor.Dispose();
        }
        IntPtr table;
        uint error = Native.GetIpForwardTable2(2, out table);
        if (error != 0)
            throw ServiceError(Result.Service, "Не удалось проверить наличие временных маршрутов", (int)error);
        try
        {
            int count = Marshal.ReadInt32(table);
            int offset = Marshal.OffsetOf(typeof(Native.ForwardTable), "First").ToInt32();
            int step = Marshal.SizeOf(typeof(Native.ForwardRow));
            for (int i = 0; i < count; i++)
            {
                var row = (Native.ForwardRow)Marshal.PtrToStructure(IntPtr.Add(table, offset + i * step),
                    typeof(Native.ForwardRow));
                if (row.PrefixLength == 32 && row.Protocol == 3 && row.Metric == 24178 &&
                    row.ValidLifetime > 0 && row.ValidLifetime <= 90 && row.Immortal == 0)
                    throw new SetupException(Result.Conflict, "Есть активные временные маршруты Amnezia Live. Дождитесь их завершения.");
            }
        }
        finally { Native.FreeMibTable(table); }
    }

    private static FileStream LockEditor(string root)
    {
        // Deny new opens of the editor while allowing its move between protected directories.
        return new FileStream(Path.Combine(root, EditorExe), FileMode.Open, FileAccess.Read, FileShare.Delete);
    }

    private static void RestartPrevious(ServiceHandle service)
    {
        uint state = QueryStatus(service, Result.Service).State;
        if (state == Native.StopPending)
        {
            WaitFor(service, Native.Stopped, Result.Service);
            state = Native.Stopped;
        }
        if (state == Native.Stopped)
            StartService(service);
    }

    private static void RestartRestored(ServiceHandle service, string root, string image, List<string> errors)
    {
        AttemptRollback(errors, "Не удалось запустить прежнюю службу", () =>
        {
            VerifyManaged(Path.Combine(root, ServiceExe), false);
            VerifyService(service, image);
            RestartPrevious(service);
        });
    }

    private static void Upgrade(ServiceHandle manager, string root, string image, Payload payload, Integration integration,
        RegistryKey registration)
    {
        UpgradeRegistration previous = registration == null ? null : integration.ReadUpgradeRegistration(registration);
        Inventory installed = previous == null ? ReadInstalled(root, false) : ReadRegisteredUpgrade(root, previous);
        if (previous == null && CheckPath(Path.Combine(root, SetupExe), false, true))
            throw new SetupException(Result.Conflict, "Адрес встроенного деинсталлятора уже занят.");
        using (ServiceHandle service = OpenService(manager, Native.QueryConfig | Native.Status | Native.Stop | Native.Start, false))
        {
            VerifyService(service, image);
            RequireIdle(root);
            var owned = new HashSet<string>(installed.Files, StringComparer.OrdinalIgnoreCase);
            foreach (string directory in payload.Directories)
            {
                string path = Path.Combine(root, directory);
                if (CheckPath(path, true, true))
                    VerifyManaged(path, true);
            }
            foreach (string file in payload.Files.Keys)
            {
                if (!owned.Contains(file) && CheckPath(Path.Combine(root, file), false, true))
                    throw new SetupException(Result.Conflict, "Файл новой версии уже существует: " + file);
            }
            var staging = new Staging(root);
            var oldFiles = new List<string>();
            var newFiles = new List<string>();
            var newDirectories = new List<string>();
            var errors = new List<string>();
            bool restart = QueryStatus(service, Result.Service).State != Native.Stopped;
            bool stopping = false, starting = false;
            try
            {
                staging.Extract(payload);
                using (FileStream editor = LockEditor(root))
                {
                    RequireIdle(root);
                    stopping = true;
                    StopService(service);
                    staging.BackUp(root, installed, oldFiles);
                }
                using (FileStream editor = LockEditor(staging.New))
                {
                    staging.Publish(root, newFiles, newDirectories);
                    starting = true;
                    StartService(service);
                    if (previous == null)
                        integration.Register(staging.Root, true);
                    else
                    {
                        UpgradeRegistration observed = integration.ReadUpgradeRegistration(registration);
                        if (observed.ManifestHash != previous.ManifestHash || observed.UninstallerHash != previous.UninstallerHash ||
                            observed.ShortcutHash != previous.ShortcutHash)
                            throw new SetupException(Result.Conflict, "Запись Amnezia Live изменилась во время обновления.");
                        var before = new[] { previous.ManifestHash, previous.UninstallerHash, UpgradeVersion };
                        var after = new[] { HashFile(Path.Combine(root, ManifestName)), HashFile(Path.Combine(root, SetupExe)), Version };
                        CommitUpgradeRegistration((name, value) => registration.SetValue(name, value, RegistryValueKind.String),
                            () => CheckFlushResult(Native.RegFlushKey(registration.Handle)), before, after, errors);
                    }
                }
            }
            catch (Exception primary)
            {
                bool newServiceStopped = !starting ||
                    AttemptRollback(errors, "Не удалось остановить новую службу", () => StopService(service));
                if (newServiceStopped)
                {
                    bool removed = true;
                    foreach (string path in newFiles)
                        removed &= AttemptRollback(errors, "Не удалось удалить новый файл " + path, () => RemoveFile(path));
                    for (int i = newDirectories.Count - 1; i >= 0; i--)
                    {
                        string path = newDirectories[i];
                        AttemptRollback(errors, "Не удалось удалить новую папку " + path, () => RemoveEmptyDirectory(path));
                    }
                    bool restored = RestoreFiles(staging, root, oldFiles, errors);
                    if (removed && restored && stopping && restart)
                        RestartRestored(service, root, image, errors);
                }
                FinishRollback(staging, oldFiles, errors, primary);
                throw;
            }
            staging.Clean(oldFiles);
        }
        for (int i = installed.Directories.Count - 1; i >= 0; i--)
            RemoveEmptyDirectory(Path.Combine(root, installed.Directories[i]));
    }

    private static bool Uninstall(ServiceHandle manager, string root, string image, Integration integration)
    {
        VerifyDirectory(root);
        integration.VerifyRegistration();
        string installedSetup = Path.Combine(root, SetupExe);
        Inventory inventory = ReadInstalled(root, true);
        VerifyInstalledHashes(root, inventory);

        using (ServiceHandle service = OpenService(manager, Native.QueryConfig | Native.Status | Native.Stop | Native.Delete | Native.Start, false))
        {
            VerifyService(service, image);
            RequireIdle(root);
            var staging = new Staging(root);
            var retired = new List<string>();
            bool restart = QueryStatus(service, Result.Service).State != Native.Stopped;
            bool stopping = false;
            string removedShortcut = null;
            try
            {
                using (FileStream editor = LockEditor(root))
                {
                    RequireIdle(root);
                    stopping = true;
                    StopService(service);
                    staging.BackUp(root, inventory, retired);
                }
                removedShortcut = integration.Unregister();
                integration.RemoveShortcut(removedShortcut);
                DeleteService(service);
            }
            catch (Exception primary)
            {
                var errors = new List<string>();
                bool restored = RestoreFiles(staging, root, retired, errors);
                if (restored && stopping && restart)
                    RestartRestored(service, root, image, errors);
                if (restored && removedShortcut != null)
                    AttemptRollback(errors, "Не удалось восстановить запись в списке приложений Windows",
                        () => integration.Register(staging.Root, true, removedShortcut.Length != 0));
                FinishRollback(staging, retired, errors, primary);
                throw;
            }
            staging.Clean(retired);
        }

        for (int i = inventory.Directories.Count - 1; i >= 0; i--)
            RemoveEmptyDirectory(Path.Combine(root, inventory.Directories[i]));
        try { RemoveFile(installedSetup); }
        catch (Exception error)
        {
            if (!(error is IOException) && !(error is UnauthorizedAccessException))
                throw;
            ScheduleDelete(installedSetup);
            string[] remaining = Directory.GetFileSystemEntries(root);
            if (remaining.Length == 1 && String.Equals(remaining[0], installedSetup, StringComparison.OrdinalIgnoreCase))
                ScheduleDelete(root);
            return true;
        }
        RemoveEmptyDirectory(root);
        return false;
    }

    private static void ScheduleDelete(string path)
    {
        if (!Native.MoveFileEx(path, null, 4))
            throw ServiceError(Result.Cleanup, "Не удалось запланировать удаление после перезагрузки: " + path);
    }

    private static void RemoveFile(string path)
    {
        if (CheckPath(path, false, true))
            AfterServiceExit(path, () => File.Delete(path));
    }

    private static void MoveInstalledFile(string source, string destination)
    {
        AfterServiceExit(source, () => File.Move(source, destination));
    }

    private static void AfterServiceExit(string path, Action action)
    {
        if (!String.Equals(Path.GetFileName(path), ServiceExe, StringComparison.OrdinalIgnoreCase))
        {
            action();
            return;
        }
        // A service can report STOPPED before Windows releases its executable image.
        var elapsed = Stopwatch.StartNew();
        while (true)
        {
            try
            {
                action();
                return;
            }
            catch (IOException error)
            {
                const int sharingViolation = unchecked((int)0x80070020);
                if (error.HResult != sharingViolation || elapsed.ElapsedMilliseconds >= 3000)
                    throw;
                Thread.Sleep(100);
            }
        }
    }

    private static void RemoveEmptyDirectory(string path)
    {
        if (CheckPath(path, true, true) && Directory.GetFileSystemEntries(path).Length == 0)
            Directory.Delete(path, false);
    }

    private static ServiceHandle OpenService(ServiceHandle manager, uint access, bool allowMissing)
    {
        ServiceHandle service = Native.OpenService(manager, ServiceName, access);
        if (!service.IsInvalid)
            return service;
        int error = Marshal.GetLastWin32Error();
        service.Dispose();
        if (allowMissing && error == 1060)
            return null;
        throw ServiceError(Result.Service, "Не удалось открыть существующую службу маршрутов", error);
    }

    private static void VerifyService(ServiceHandle service, string image)
    {
        int needed;
        if (Native.QueryServiceConfig(service, IntPtr.Zero, 0, out needed) || Marshal.GetLastWin32Error() != 122 || needed <= 0)
            throw ServiceError(Result.Service, "Не удалось определить параметры службы");
        IntPtr buffer = Marshal.AllocHGlobal(needed);
        try
        {
            if (!Native.QueryServiceConfig(service, buffer, needed, out needed))
                throw ServiceError(Result.Service, "Не удалось прочитать параметры службы");
            var configuration = (Native.ServiceConfig)Marshal.PtrToStructure(buffer, typeof(Native.ServiceConfig));
            if (configuration.Type != Native.OwnProcess ||
                configuration.StartType != Native.AutoStart || configuration.ErrorControl != 1 ||
                !String.IsNullOrEmpty(Marshal.PtrToStringUni(configuration.LoadOrderGroup)) ||
                !String.IsNullOrEmpty(Marshal.PtrToStringUni(configuration.Dependencies)) ||
                !String.Equals(Marshal.PtrToStringUni(configuration.Account), "LocalSystem", StringComparison.OrdinalIgnoreCase) ||
                !String.Equals(Marshal.PtrToStringUni(configuration.Image), image, StringComparison.Ordinal))
                throw new SetupException(Result.Owner, "Путь службы или учётная запись Windows не совпадают с установкой.");
        }
        finally { Marshal.FreeHGlobal(buffer); }
    }

    private static void SetPrivileges(ServiceHandle service)
    {
        IntPtr names = Marshal.StringToHGlobalUni("SeChangeNotifyPrivilege\0");
        try
        {
            var privileges = new Native.RequiredPrivileges { Names = names };
            if (!Native.ChangeServiceConfig2(service, 6, ref privileges))
                throw ServiceError(Result.Service, "Не удалось задать привилегии службы маршрутов");
        }
        finally { Marshal.FreeHGlobal(names); }
    }

    private static Native.ServiceStatus QueryStatus(ServiceHandle service, Result result)
    {
        Native.ServiceStatus status;
        if (!Native.QueryServiceStatus(service, out status))
            throw ServiceError(result, "Не удалось проверить состояние службы маршрутов");
        return status;
    }

    private static void WaitFor(ServiceHandle service, uint state, Result result)
    {
        var elapsed = Stopwatch.StartNew();
        do
        {
            Native.ServiceStatus status = QueryStatus(service, result);
            if (status.State == state)
                return;
            if (state == Native.Running && status.State == Native.Stopped)
                throw new SetupException(result, "Служба маршрутов завершилась при запуске. Коды Windows/службы: " +
                    status.Win32ExitCode + "/" + status.ServiceExitCode);
            Thread.Sleep(200);
        }
        while (elapsed.Elapsed < TimeSpan.FromSeconds(30));
        throw new SetupException(result, "Служба маршрутов не перешла в нужное состояние за 30 секунд.");
    }

    private static void StopService(ServiceHandle service)
    {
        Native.ServiceStatus status = QueryStatus(service, Result.Service);
        if (status.State == Native.Stopped)
            return;
        if (status.State == Native.StartPending)
        {
            try { WaitFor(service, Native.Running, Result.Service); }
            catch (SetupException)
            {
                if (QueryStatus(service, Result.Service).State == Native.Stopped)
                    return;
                throw;
            }
            status = QueryStatus(service, Result.Service);
        }
        if (status.State != Native.Stopped && status.State != Native.StopPending &&
            !Native.ControlService(service, 1, out status) && Marshal.GetLastWin32Error() != 1062)
            throw ServiceError(Result.Service, "Не удалось остановить службу маршрутов");
        WaitFor(service, Native.Stopped, Result.Service);
    }

    private static void DeleteService(ServiceHandle service)
    {
        if (!Native.DeleteService(service))
            throw ServiceError(Result.Service, "Не удалось удалить регистрацию службы маршрутов");
    }

    private static SetupException ServiceError(Result result, string action, int? error = null)
    {
        var cause = new Win32Exception(error ?? Marshal.GetLastWin32Error());
        return new SetupException(result, action + ". " + cause.Message + " (" + cause.NativeErrorCode + ")");
    }

    private sealed class ServiceHandle : SafeHandleZeroOrMinusOneIsInvalid
    {
        private ServiceHandle() : base(true) { }

        protected override bool ReleaseHandle()
        {
            return Native.CloseServiceHandle(handle);
        }
    }

    private static class Native
    {
        internal const uint QueryConfig = 0x0001;
        internal const uint ChangeConfig = 0x0002;
        internal const uint Status = 0x0004;
        internal const uint Start = 0x0010;
        internal const uint Stop = 0x0020;
        internal const uint Delete = 0x10000;
        internal const uint OwnProcess = 0x10;
        internal const uint AutoStart = 2;
        internal const uint Stopped = 1;
        internal const uint StartPending = 2;
        internal const uint StopPending = 3;
        internal const uint Running = 4;

        [StructLayout(LayoutKind.Sequential)]
        internal struct SecurityAttributes
        {
            internal int Length;
            internal IntPtr Descriptor;
            internal int Inherit;
        }

        [StructLayout(LayoutKind.Sequential)]
        internal struct RequiredPrivileges
        {
            internal IntPtr Names;
        }

        [StructLayout(LayoutKind.Sequential)]
        internal struct ServiceStatus
        {
            internal uint Type;
            internal uint State;
            internal uint Accepted;
            internal uint Win32ExitCode;
            internal uint ServiceExitCode;
            internal uint Checkpoint;
            internal uint WaitHint;
        }

        // NETIOAPI MIB_IPFORWARD_ROW2, with the fields used by the lease guard.
        [StructLayout(LayoutKind.Explicit, Size = 104)]
        internal struct ForwardRow
        {
            [FieldOffset(40)] internal byte PrefixLength;
            [FieldOffset(76)] internal uint ValidLifetime;
            [FieldOffset(84)] internal uint Metric;
            [FieldOffset(88)] internal uint Protocol;
            [FieldOffset(95)] internal byte Immortal;
        }

        [StructLayout(LayoutKind.Explicit)]
        internal struct ForwardTable
        {
            [FieldOffset(0)] internal uint Count;
            [FieldOffset(8)] internal ForwardRow First;
        }

        [ComImport, Guid("000214F9-0000-0000-C000-000000000046"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
        internal interface ShellLink
        {
            void GetPath(IntPtr path, int length, IntPtr data, uint flags);
            void GetIDList(out IntPtr identifier);
            void SetIDList(IntPtr identifier);
            void GetDescription(IntPtr text, int length);
            void SetDescription([MarshalAs(UnmanagedType.LPWStr)] string text);
            void GetWorkingDirectory(IntPtr directory, int length);
            void SetWorkingDirectory([MarshalAs(UnmanagedType.LPWStr)] string directory);
            void GetArguments(IntPtr arguments, int length);
            void SetArguments([MarshalAs(UnmanagedType.LPWStr)] string arguments);
            void GetHotkey(out short hotkey);
            void SetHotkey(short hotkey);
            void GetShowCmd(out int command);
            void SetShowCmd(int command);
            void GetIconLocation(IntPtr path, int length, out int index);
            void SetIconLocation([MarshalAs(UnmanagedType.LPWStr)] string path, int index);
            void SetRelativePath([MarshalAs(UnmanagedType.LPWStr)] string path, uint reserved);
            void Resolve(IntPtr window, uint flags);
            void SetPath([MarshalAs(UnmanagedType.LPWStr)] string path);
        }

        [StructLayout(LayoutKind.Sequential)]
        internal struct ServiceConfig
        {
            internal uint Type;
            internal uint StartType;
            internal uint ErrorControl;
            internal IntPtr Image;
            internal IntPtr LoadOrderGroup;
            internal uint Tag;
            internal IntPtr Dependencies;
            internal IntPtr Account;
            internal IntPtr DisplayName;
        }

        [ComImport, Guid("00000001-0000-0000-C000-000000000046"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
        internal interface ClassFactory
        {
            void CreateInstance(IntPtr outer, ref Guid implementation, [MarshalAs(UnmanagedType.Interface)] out object instance);
            void LockServer([MarshalAs(UnmanagedType.Bool)] bool locked);
        }

        [DllImport("shell32.dll", ExactSpelling = true)]
        internal static extern int SHGetKnownFolderPath(ref Guid folder, uint flags, IntPtr token, out IntPtr path);

        [DllImport("windows.storage.dll", EntryPoint = "DllGetClassObject", ExactSpelling = true)]
        internal static extern int ShellGetClassObject(ref Guid clsid, ref Guid iid,
            [MarshalAs(UnmanagedType.Interface)] out ClassFactory factory);

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        internal static extern bool CreateDirectory(string path, ref SecurityAttributes attributes);

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        internal static extern bool MoveFileEx(string source, string destination, uint flags);

        [DllImport("kernel32.dll", SetLastError = true)]
        internal static extern bool CloseHandle(IntPtr handle);

        [DllImport("kernel32.dll", SetLastError = true)]
        internal static extern SafeProcessHandle OpenProcess(uint access, bool inherit, int processId);

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        internal static extern bool QueryFullProcessImageName(SafeProcessHandle process, uint flags, StringBuilder image, ref int length);

        [DllImport("advapi32.dll", SetLastError = true)]
        internal static extern bool CreateRestrictedToken(IntPtr token, uint flags, uint disableCount, IntPtr disabledSids,
            uint deleteCount, IntPtr deletedPrivileges, uint restrictCount, IntPtr restrictedSids, out IntPtr newToken);

        [DllImport("iphlpapi.dll")]
        internal static extern uint GetIpForwardTable2(ushort family, out IntPtr table);

        [DllImport("iphlpapi.dll")]
        internal static extern void FreeMibTable(IntPtr table);

        [DllImport("advapi32.dll", ExactSpelling = true)]
        internal static extern int RegFlushKey(SafeRegistryHandle key);

        [DllImport("advapi32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        internal static extern ServiceHandle OpenSCManager(string machine, string database, uint access);

        [DllImport("advapi32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        internal static extern ServiceHandle OpenService(ServiceHandle manager, string name, uint access);

        [DllImport("advapi32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        internal static extern ServiceHandle CreateService(ServiceHandle manager, string name, string displayName, uint access,
            uint type, uint start, uint error, string image, string group, IntPtr tag, string dependencies, string account, string password);

        [DllImport("advapi32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        internal static extern bool QueryServiceConfig(ServiceHandle service, IntPtr configuration, int capacity, out int needed);

        [DllImport("advapi32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        internal static extern bool ChangeServiceConfig2(ServiceHandle service, uint level, ref RequiredPrivileges privileges);

        [DllImport("advapi32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        internal static extern bool StartService(ServiceHandle service, uint count, IntPtr arguments);

        [DllImport("advapi32.dll", SetLastError = true)]
        internal static extern bool QueryServiceStatus(ServiceHandle service, out ServiceStatus status);

        [DllImport("advapi32.dll", SetLastError = true)]
        internal static extern bool ControlService(ServiceHandle service, uint control, out ServiceStatus status);

        [DllImport("advapi32.dll", SetLastError = true)]
        internal static extern bool DeleteService(ServiceHandle service);

        [DllImport("advapi32.dll", SetLastError = true)]
        internal static extern bool CloseServiceHandle(IntPtr service);
    }
}
