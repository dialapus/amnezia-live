using System;
using System.Collections;
using System.Collections.Generic;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Security.AccessControl;
using System.Security.Cryptography;
using System.Security.Principal;
using System.Text;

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

    private static void Reject(string label, Action action)
    {
        try { action(); }
        catch (TargetInvocationException error)
        {
            Assert(error.InnerException.GetType().Name == "SetupException", label);
            return;
        }
        throw new Exception("accepted " + label);
    }

    private static void CheckUpgradeRegistration()
    {
        Call("CheckFlushResult", 0);
        Reject("native registry flush failure triggers an error", () => Call("CheckFlushResult", 112));
        var protectedKey = new RawSecurityDescriptor("O:BAG:BAD:AI(A;ID;KR;;;BU)(A;ID;KA;;;BA)(A;ID;KA;;;SY)" +
            "(A;CIIOID;GA;;;CO)(A;ID;0x3001f;;;S-1-5-13)");
        Assert((bool)Call("IsProtectedRegistration", protectedKey), "upgrade accepts protected historical HKLM ACL");
        foreach (string descriptor in new[]
        {
            "O:BUG:BAD:(A;;KA;;;BA)", "O:BAG:BAD:(A;;KW;;;BU)", "O:BAG:BAD:(A;;0x3001f;;;S-1-5-13)"
        })
            Assert(!(bool)Call("IsProtectedRegistration", new RawSecurityDescriptor(descriptor)),
                "upgrade rejects untrusted registry owner or write grant " + descriptor);

        var names = new[] { "ManifestSha256", "UninstallerSha256", "DisplayVersion" };
        var before = new[] { "old-manifest", "old-uninstaller", "1.4.0" };
        var after = new[] { "new-manifest", "new-uninstaller", "1.4.1" };
        for (int failAt = 0; failAt <= names.Length; failAt++)
        {
            var values = new Dictionary<string, string> { { "ShortcutSha256", "existing" }, { "OtherField", "preserve" } };
            for (int i = 0; i < names.Length; i++)
                values.Add(names[i], before[i]);
            int writes = 0;
            bool failOnce = true;
            Action fail = () =>
            {
                if (failOnce && writes++ == failAt)
                {
                    failOnce = false;
                    throw new IOException("simulated registration failure");
                }
            };
            var errors = new List<string>();
            try
            {
                Call("CommitUpgradeRegistration", new Action<string, string>((name, value) =>
                {
                    values[name] = value;
                    fail();
                }), fail, before, after, errors);
                throw new Exception("simulated write unexpectedly succeeded");
            }
            catch (TargetInvocationException error)
            {
                Assert(error.InnerException is IOException && errors.Count == 0 &&
                    values[names[0]] == before[0] && values[names[1]] == before[1] && values[names[2]] == before[2] &&
                    values["ShortcutSha256"] == "existing" && values["OtherField"] == "preserve",
                    "registry rollback restores all prior values after failure at operation " + (failAt + 1));
            }
        }

        var written = new List<string>();
        var rollbackErrors = new List<string>();
        try
        {
            Call("CommitUpgradeRegistration", new Action<string, string>((name, value) =>
            {
                written.Add(value);
                if (value == after[2] || value == before[1])
                    throw new IOException("simulated registration failure");
            }), new Action(() => { }), before, after, rollbackErrors);
            throw new Exception("simulated write unexpectedly succeeded");
        }
        catch (TargetInvocationException error)
        {
            Assert(error.InnerException is IOException && rollbackErrors.Count == 1 && written.Contains(before[0]),
                "registration rollback reports blocked writes and still attempts remaining values");
        }
    }

    private static void CheckInstalledFileHashes(string scratch, string[] lines)
    {
        string root = Path.Combine(scratch, "prior-hash-check");
        Directory.CreateDirectory(Path.Combine(root, "_internal"));
        var manifest = (string[])lines.Clone();
        var files = new[] { "AmneziaLive.exe", "AmneziaLiveRoutes.exe", @"_internal\conf.dll" };
        try
        {
            for (int i = 0; i < files.Length; i++)
            {
                string path = Path.Combine(root, files[i]);
                File.WriteAllText(path, files[i]);
                manifest[i + 3] = files[i] + "\t" + (string)Call("HashFile", path);
            }
            using (var source = new MemoryStream(Encoding.UTF8.GetBytes(String.Join("\r\n", manifest))))
            {
                string digest = (string)Call("Hash", source);
                source.Position = 0;
                object inventory = Call("ParseRegisteredManifest", source, digest);
                Call("VerifyInstalledHashes", root, inventory);
                Assert(true, "registered upgrade validates unchanged files");
                File.WriteAllText(Path.Combine(root, files[2]), "changed");
                Reject("registered upgrade detects a modified file despite a matching manifest",
                    () => Call("VerifyInstalledHashes", root, inventory));
            }
        }
        finally
        {
            foreach (string file in files)
                File.Delete(Path.Combine(root, file));
            Directory.Delete(Path.Combine(root, "_internal"));
            Directory.Delete(root);
        }
    }

    [STAThread]
    private static int Main(string[] args)
    {
        binary = Assembly.LoadFile(Path.GetFullPath(args[0]));
        setup = binary.GetType("Setup", true);
        Assert(binary.GetName().Version.ToString() == "1.4.1.0", "setup release metadata");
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
        var priorManifest = new[] { fakeHash, install[1], install[2], install[3], install[4], install[5] };
        using (var prior = new MemoryStream(Encoding.UTF8.GetBytes(String.Join("\r\n", priorManifest))))
        {
            string priorDigest = (string)Call("Hash", prior);
            prior.Position = 0;
            Assert(Call("ParseRegisteredManifest", prior, priorDigest) != null,
                "upgrade accepts the old payload digest only with the exact registered manifest hash");
            prior.Position = 0;
            Reject("upgrade rejects a mismatched registered manifest hash", () => Call("ParseRegisteredManifest", prior, digest));
        }
        using (var malformed = new MemoryStream(Encoding.UTF8.GetBytes(String.Join("\r\n", old))))
        {
            string malformedDigest = (string)Call("Hash", malformed);
            malformed.Position = 0;
            Reject("upgrade requires per-file hashes even when the manifest matches registration",
                () => Call("ParseRegisteredManifest", malformed, malformedDigest));
        }
        var registration = setup.GetNestedType("UpgradeRegistration", BindingFlags.NonPublic);
        Assert(Activator.CreateInstance(registration, BindingFlags.NonPublic | BindingFlags.Instance,
            null, new object[] { "1.4.0", fakeHash, digest, "" }, null) != null, "upgrade admits a valid 1.4.0 record");
        foreach (string version in new[] { "1.3.0", "1.4.1", "1.4.2" })
            Reject("registered upgrade rejects " + version, () => Activator.CreateInstance(registration,
                BindingFlags.NonPublic | BindingFlags.Instance, null, new object[] { version, fakeHash, digest, "" }, null));
        CheckUpgradeRegistration();
        CheckInstalledFileHashes(args[1], priorManifest);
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
