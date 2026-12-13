using System;
using System.Collections;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Security.Principal;

internal static class Offline
{
    private static int count;
    private static Type setup;
    private static Assembly binary;

    private static void Assert(bool condition, string test)
    {
        if (!condition)
            throw new Exception(test);
        ++count;
        Console.WriteLine("PASS " + test);
    }

    private static object Call(string name, params object[] args)
    {
        return setup.GetMethod(name, BindingFlags.Static | BindingFlags.NonPublic).Invoke(null, args);
    }

    private static void Invalid(string label, string[] manifest, bool hashes)
    {
        try { Call("ParseInstalled", manifest, hashes); }
        catch (TargetInvocationException error)
        {
            Assert(error.InnerException.GetType().Name == "SetupException", label);
            return;
        }
        throw new Exception("accepted " + label);
    }

    private static byte[] Read(Stream source)
    {
        using (source)
        using (var buffer = new MemoryStream())
        {
            source.CopyTo(buffer);
            return buffer.ToArray();
        }
    }

    [STAThread]
    private static int Main(string[] args)
    {
        binary = Assembly.LoadFile(Path.GetFullPath(args[0]));
        setup = binary.GetType("Setup", true);
        Assert(binary.GetName().Version.ToString() == "1.4.0.0", "setup release metadata");
        var companion = Assembly.Load(Read(binary.GetManifestResourceStream("AmneziaLive.Uninstall.exe")));
        Assert(companion.GetName().Version == binary.GetName().Version &&
            companion.GetManifestResourceNames().Length == 0 &&
            companion.GetName().ProcessorArchitecture == ProcessorArchitecture.Amd64, "embedded x64 uninstall companion without a duplicate ZIP");
        string digest = (string)binary.GetType("PayloadDigest").GetField("Sha256", BindingFlags.NonPublic | BindingFlags.Static).GetRawConstantValue();
        using (var stream = binary.GetManifestResourceStream("AmneziaLive.Payload.zip"))
        {
            Assert((string)Call("Hash", stream) == digest, "embedded zip matches build SHA256");
            stream.Position = 0;
            using (var archive = new ZipArchive(stream, ZipArchiveMode.Read))
                Assert(Call("ReadPayload", archive, Path.Combine(args[1], "fake-program-files")) != null, "valid embedded package passes package validator");
        }
        string fakeHash = new string('C', 64);
        var old = new[] { fakeHash, "AmneziaLive.exe", "AmneziaLiveRoutes.exe", @"_internal\conf.dll" };
        Assert(Call("ParseInstalled", old, false) != null, "1.3 inventory accepts protected manifest format without pinning a private release");
        Invalid("legacy inventory rejects traversal", new[] { fakeHash, old[1], old[2], old[3], @"..\foreign" }, false);
        Invalid("legacy inventory rejects absolute or alternate streams", new[] { fakeHash, old[1], old[2], old[3], @"C:\foreign" }, false);
        Invalid("legacy inventory rejects setup-owned path", new[] { fakeHash, old[1], old[2], old[3], "AmneziaLiveSetup.exe" }, false);
        Invalid("legacy inventory rejects case-insensitive duplicate", new[] { fakeHash, old[1], old[2], old[3], @"_INTERNAL\CONF.DLL" }, false);
        Invalid("legacy inventory rejects file-directory collision", new[] { fakeHash, old[1], old[2], old[3], "_internal" }, false);
        var install = new[] { digest, "_internal\\", "empty\\", old[1] + "\t" + fakeHash, old[2] + "\t" + fakeHash, old[3] + "\t" + fakeHash };
        object inventory = Call("ParseInstalled", install, true);
        Assert(((IList)inventory.GetType().GetField("Directories", BindingFlags.NonPublic | BindingFlags.Instance).GetValue(inventory)).Contains("empty"),
            "1.4 inventory retains empty package directories for removal");
        Assert(((IDictionary)inventory.GetType().GetField("Hashes", BindingFlags.NonPublic | BindingFlags.Instance).GetValue(inventory)).Count == 3,
            "1.4 inventory binds the installed file list to per-file SHA256 values");
        Invalid("1.4 inventory rejects invalid file digest", new[] { digest, install[1], install[2], install[3], install[4], old[3] + "\tBAD" }, true);
        Invalid("1.4 inventory rejects a different release digest", new[] { fakeHash, install[1], install[2], install[3], install[4], install[5] }, true);
        var source = Path.Combine(args[1], "guard-source");
        var destination = Path.Combine(args[1], "guard-destination");
        File.WriteAllText(source, "test");
        try
        {
            using (var guard = new FileStream(source, FileMode.Open, FileAccess.Read, FileShare.Delete))
            {
                try { File.OpenRead(source).Dispose(); throw new Exception("new editor read succeeded"); }
                catch (IOException) { ++count; Console.WriteLine("PASS editor guard denies new opens"); }
                File.Move(source, destination);
                Assert(File.Exists(destination) && !File.Exists(source), "editor can move into backup while new opens are denied");
            }
            File.WriteAllText(source, "foreign");
            try { File.Move(destination, source); throw new Exception("existing file was overwritten"); }
            catch (IOException) { Assert(File.ReadAllText(source) == "foreign", "publishing cannot overwrite a foreign path"); }
        }
        finally
        {
            File.Delete(source);
            File.Delete(destination);
        }
        using (var identity = WindowsIdentity.GetCurrent())
        using (var integration = (IDisposable)Activator.CreateInstance(setup.GetNestedType("Integration", BindingFlags.NonPublic),
            BindingFlags.Instance | BindingFlags.NonPublic, null, new object[] { args[1], identity }, null))
        {
            var linkBytes = (byte[])integration.GetType().GetMethod("ShortcutBytes", BindingFlags.Instance | BindingFlags.NonPublic)
                .Invoke(integration, new object[] { args[1] });
            Assert(linkBytes.Length > 76 && BitConverter.ToInt32(linkBytes, 0) == 76 &&
                !File.Exists(Path.Combine(args[1], "shortcut.lnk")), "ShellLink COM serializes a scratch link and cleans up without writing to Programs");
        }
        var actionErrors = new System.Collections.Generic.List<string>();
        Assert(!(bool)Call("AttemptRollback", actionErrors, "first step", new Action(() => { throw new IOException("scratch lock"); })) &&
            (bool)Call("AttemptRollback", actionErrors, "second step", new Action(() => { })) &&
            actionErrors.Count == 1 && actionErrors[0].Contains("first step"),
            "rollback records one failure and continues independent operations");

        var caseRoot = Path.Combine(args[1], "rollback-case");
        var backup = Path.Combine(caseRoot, "old");
        var installRoot = Path.Combine(caseRoot, "install");
        Directory.CreateDirectory(backup);
        Directory.CreateDirectory(installRoot);
        var stagingType = setup.GetNestedType("Staging", BindingFlags.NonPublic);
        var staging = System.Runtime.Serialization.FormatterServices.GetUninitializedObject(stagingType);
        stagingType.GetField("Old", BindingFlags.Instance | BindingFlags.NonPublic).SetValue(staging, backup);
        stagingType.GetField("Root", BindingFlags.Instance | BindingFlags.NonPublic).SetValue(staging, caseRoot);
        File.WriteAllText(Path.Combine(backup, "conflict"), "original");
        File.WriteAllText(Path.Combine(installRoot, "conflict"), "foreign");
        File.WriteAllText(Path.Combine(backup, "restores"), "second");
        var files = new System.Collections.Generic.List<string> { "conflict", "restores" };
        var errors = new System.Collections.Generic.List<string>();
        Assert(!(bool)Call("RestoreFiles", staging, installRoot, files, errors) && errors.Count == 1 &&
            File.ReadAllText(Path.Combine(installRoot, "restores")) == "second" &&
            File.ReadAllText(Path.Combine(installRoot, "conflict")) == "foreign",
            "rollback restores independent original files even if an earlier path is occupied");
        try { Call("FinishRollback", staging, files, errors, new IOException("primary failure")); }
        catch (TargetInvocationException error)
        {
            Assert(error.InnerException.Message.Contains(errors[0]) && error.InnerException.Message.Contains(caseRoot) &&
                File.ReadAllText(Path.Combine(backup, "conflict")) == "original",
                "partial rollback reports the staging path and preserves the failed restore");
        }

        var serviceFile = Path.Combine(caseRoot, "AmneziaLiveRoutes.exe");
        var movedServiceFile = Path.Combine(backup, "AmneziaLiveRoutes.exe");
        File.WriteAllText(serviceFile, "dummy service bytes");
        using (var handle = new FileStream(serviceFile, FileMode.Open, FileAccess.Read, FileShare.Read))
        {
            var release = new System.Threading.Thread(() =>
            {
                System.Threading.Thread.Sleep(300);
                handle.Dispose();
            });
            release.Start();
            var elapsed = System.Diagnostics.Stopwatch.StartNew();
            try
            {
                Call("MoveInstalledFile", serviceFile, movedServiceFile);
                Assert(elapsed.ElapsedMilliseconds >= 250 && File.Exists(movedServiceFile),
                    "service image sharing violation retries until the old handle closes");
            }
            finally { release.Join(); }
        }
        using (var handle = new FileStream(movedServiceFile, FileMode.Open, FileAccess.Read, FileShare.Read))
        {
            var elapsed = System.Diagnostics.Stopwatch.StartNew();
            try { Call("RemoveFile", movedServiceFile); throw new Exception("service file unexpectedly removed"); }
            catch (TargetInvocationException error)
            {
                Assert(error.InnerException is IOException && elapsed.ElapsedMilliseconds >= 2800 &&
                    elapsed.ElapsedMilliseconds < 5000 && File.Exists(movedServiceFile),
                    "persistent service image sharing violation has a bounded retry and preserves the file");
            }
        }
        File.Delete(movedServiceFile);
        File.Delete(Path.Combine(backup, "conflict"));
        File.Delete(Path.Combine(installRoot, "conflict"));
        File.Delete(Path.Combine(installRoot, "restores"));
        Directory.Delete(backup);
        Directory.Delete(installRoot);
        Directory.Delete(caseRoot);
        Console.WriteLine(count + " offline checks passed");
        return 0;
    }
}
