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
using Microsoft.Win32.SafeHandles;

internal static class Setup
{
    private const string Title = "Amnezia Live";
    private const string ServiceName = "AmneziaLiveRoutes";
    private const string ServiceExe = ServiceName + ".exe";
    private const string ManifestName = ".amnezia-live-manifest";
    private const string PayloadName = "AmneziaLive.Payload.zip";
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
        Cleanup = 10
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

        internal string Manifest()
        {
            var paths = new List<string>(Files.Keys);
            paths.Sort(StringComparer.OrdinalIgnoreCase);
            var manifest = new StringBuilder(PayloadDigest.Sha256).Append('\n');
            foreach (string path in paths)
                manifest.Append(path).Append('\n');
            return manifest.ToString();
        }
    }

    [STAThread]
    private static int Main(string[] args)
    {
        bool quiet = Array.IndexOf(args, "--quiet") >= 0;
        bool uninstall = false;
        bool quietSeen = false;
        string expectedOwner = null;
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
                    try { Run(uninstall, owner); }
                    finally { mutex.ReleaseMutex(); }
                }
            }

            if (!quiet)
                MessageBox.Show(uninstall ? "Amnezia Live удалена." : "Amnezia Live установлена. Служба маршрутов запущена.",
                    Title, MessageBoxButtons.OK, MessageBoxIcon.Information);
            return (int)Result.Success;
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

    private static void Run(bool uninstall, string owner)
    {
        string root = Path.Combine(ProgramFiles(), Title);
        CheckPath(Path.GetDirectoryName(root), true, false);
        string image = "\"" + Path.Combine(root, ServiceExe) + "\" " + owner;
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
                    using (ServiceHandle manager = Native.OpenSCManager(null, null, uninstall ? 1u : 3u))
                    {
                        if (manager.IsInvalid)
                            throw ServiceError(Result.Service, "Не удалось открыть диспетчер служб");
                        if (uninstall)
                            Uninstall(manager, root, image, payload);
                        else
                            Install(manager, root, image, payload);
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
        Guid folder = new Guid("6D809377-6AF0-444B-8957-A3773F02200E");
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
                String.Equals(relative, ManifestName, StringComparison.OrdinalIgnoreCase) || !entries.Add(relative))
                throw new SetupException(Result.Payload, "Недопустимый или повторяющийся путь в архиве: " + entry.FullName);
            if (!directory)
            {
                if (directories.ContainsKey(relative))
                    throw new SetupException(Result.Payload, "Файл и папка имеют одинаковый путь: " + entry.FullName);
                payload.Files.Add(relative, entry);
            }
        }
        if (!payload.Files.ContainsKey("AmneziaLive.exe") || !payload.Files.ContainsKey(ServiceExe) ||
            !directories.ContainsKey("_internal"))
            throw new SetupException(Result.Payload, "В архиве отсутствуют AmneziaLive.exe, AmneziaLiveRoutes.exe или _internal.");
        return payload;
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

    private static void Install(ServiceHandle manager, string root, string image, Payload payload)
    {
        if (CheckPath(root, true, true))
            throw new SetupException(Result.Conflict, "Папка установки уже существует: " + root);
        using (ServiceHandle existing = OpenService(manager, Native.QueryConfig, true))
        {
            if (existing != null)
                throw new SetupException(Result.Conflict, "Служба маршрутов уже существует.");
        }

        var files = new List<string>();
        var directories = new List<string>();
        ServiceHandle service = null;
        try
        {
            CreateRoot(root);
            directories.Add(root);
            VerifyDirectory(root);
            foreach (string relative in payload.Directories)
            {
                string path = Path.Combine(root, relative);
                CheckPath(Path.GetDirectoryName(path), true, false);
                if (CheckPath(path, true, true))
                    throw new SetupException(Result.Conflict, "Папка из архива уже существует: " + path);
                Directory.CreateDirectory(path);
                directories.Add(path);
            }
            foreach (var item in payload.Files)
            {
                string path = Path.Combine(root, item.Key);
                CheckPath(Path.GetDirectoryName(path), true, false);
                using (Stream input = item.Value.Open())
                using (var output = new FileStream(path, FileMode.CreateNew, FileAccess.Write, FileShare.None))
                {
                    files.Add(path);
                    input.CopyTo(output);
                }
            }
            string manifest = Path.Combine(root, ManifestName);
            using (var output = new FileStream(manifest, FileMode.CreateNew, FileAccess.Write, FileShare.None))
            using (var writer = new StreamWriter(output, new UTF8Encoding(false)))
            {
                files.Add(manifest);
                writer.Write(payload.Manifest());
            }

            service = Native.CreateService(manager, ServiceName, Title + " Routes",
                Native.ChangeConfig | Native.Start | Native.Status | Native.Stop | Native.Delete,
                Native.OwnProcess, Native.AutoStart, 1, image, null, IntPtr.Zero, null, null, null);
            if (service.IsInvalid)
                throw ServiceError(Result.Service, "Не удалось зарегистрировать службу маршрутов");
            SetPrivileges(service);
            if (!Native.StartService(service, 0, IntPtr.Zero))
                throw ServiceError(Result.Start, "Не удалось запустить службу маршрутов");
            WaitFor(service, Native.Running, Result.Start);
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
                foreach (string file in files)
                    RemoveFile(file);
                for (int i = directories.Count - 1; i >= 0; i--)
                    RemoveEmptyDirectory(directories[i]);
            }
            catch (Exception rollback)
            {
                throw new SetupException(Result.Cleanup, primary.Message + Environment.NewLine +
                    "Откат не завершён: " + rollback.Message);
            }
            throw;
        }
        finally
        {
            if (service != null)
                service.Dispose();
        }
    }

    private static void Uninstall(ServiceHandle manager, string root, string image, Payload payload)
    {
        VerifyDirectory(root);
        string manifest = Path.Combine(root, ManifestName);
        if (!CheckPath(manifest, false, true) ||
            File.ReadAllText(manifest, new UTF8Encoding(false, true)) != payload.Manifest())
            throw new SetupException(Result.Conflict, "Для удаления используйте тот же выпуск установщика, которым была выполнена установка.");

        using (ServiceHandle service = OpenService(manager, Native.QueryConfig | Native.Status | Native.Stop | Native.Delete, false))
        {
            VerifyService(service, image);
            foreach (var file in payload.Files)
            {
                string path = Path.Combine(root, file.Key);
                if (!CheckPath(path, false, true))
                    continue;
                using (Stream installed = File.OpenRead(path))
                using (Stream original = file.Value.Open())
                {
                    if (installed.Length != file.Value.Length || Hash(installed) != Hash(original))
                        throw new SetupException(Result.Conflict, "Установленный файл изменён: " + path);
                }
            }
            foreach (string directory in payload.Directories)
                CheckPath(Path.Combine(root, directory), true, true);

            StopService(service);
            foreach (string path in payload.Files.Keys)
                RemoveFile(Path.Combine(root, path));
            for (int i = payload.Directories.Count - 1; i >= 0; i--)
                RemoveEmptyDirectory(Path.Combine(root, payload.Directories[i]));
            DeleteService(service);
        }

        RemoveFile(manifest);
        RemoveEmptyDirectory(root);
    }

    private static void RemoveFile(string path)
    {
        if (CheckPath(path, false, true))
            File.Delete(path);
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

        [DllImport("shell32.dll", ExactSpelling = true)]
        internal static extern int SHGetKnownFolderPath(ref Guid folder, uint flags, IntPtr token, out IntPtr path);

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        internal static extern bool CreateDirectory(string path, ref SecurityAttributes attributes);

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
