// JevDive Setup: the one-file installer.
//
// Squirrel's own Setup.exe embeds its payload through WriteZipToSetup, a 32-bit helper
// that cannot hold a package much over a gigabyte, so a JevDive release (which carries
// a whole toolchain) silently lost its payload. This stub does what that helper does -
// unpack Update.exe, the .nupkg and RELEASES, then run "Update.exe --install ." - but as a
// 64-bit process, streaming the zip that packaging/make_setup.ps1 appended to this exe.
//
// Update.exe installs into the folder next to the one it is run from, named after the
// package (RELEASES' app name), so the payload is unpacked into %LOCALAPPDATA%\JevDiveSetup:
// its parent is %LOCALAPPDATA%, and the app lands in %LOCALAPPDATA%\JevDive.
//
// Usage: JevDiveSetup.exe [--silent]
//   no flag or any other flag: install, then start JevDive
//   --silent: install without a window and do not start the app
using System;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Windows.Forms;

static class Program
{
    static bool installed;

    static int Main(string[] args)
    {
        bool silent = false;
        foreach (string a in args) if (a == "--silent") silent = true;

        string exe = Assembly.GetExecutingAssembly().Location;
        string local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
        string temp = Path.Combine(local, "JevDiveSetup");
        Log("start " + exe + " args=" + string.Join(" ", args));
        try
        {
            long start = FindPayload(exe);
            Log("payload at " + start);
            if (start < 0) throw new Exception("The installer payload is missing. Download JevDiveSetup.exe again.");

            if (Directory.Exists(temp)) Directory.Delete(temp, true);
            Directory.CreateDirectory(temp);
            Log("unpacking to " + temp);
            using (FileStream fs = new FileStream(exe, FileMode.Open, FileAccess.Read, FileShare.Read, 1 << 20))
            using (SubStream sub = new SubStream(fs, start, fs.Length - start))
            using (ZipArchive zip = new ZipArchive(sub, ZipArchiveMode.Read))
            {
                foreach (ZipArchiveEntry e in zip.Entries)
                {
                    string target = Path.Combine(temp, Path.GetFileName(e.FullName));
                    using (Stream input = e.Open())
                    using (FileStream output = new FileStream(target, FileMode.Create, FileAccess.Write, FileShare.None, 1 << 20))
                        input.CopyTo(output, 1 << 20);
                }
            }

            string update = Path.Combine(temp, "Update.exe");
            if (!File.Exists(update)) throw new Exception("The installer payload has no Update.exe.");
            ProcessStartInfo psi = new ProcessStartInfo(update, silent ? "--install . --silent" : "--install .");
            psi.WorkingDirectory = temp;
            psi.UseShellExecute = false;
            psi.CreateNoWindow = true;
            using (Process p = Process.Start(psi))
            {
                p.WaitForExit();
                Log("Update.exe exit " + p.ExitCode);
                if (p.ExitCode != 0)
                {
                    Fail("JevDive could not be installed (the installer exited with code " + p.ExitCode + ").", silent);
                    return p.ExitCode;
                }
            }
            installed = true;
        }
        catch (Exception ex)
        {
            Log("error " + ex.ToString());
            Fail(ex.Message, silent);
            return 1;
        }
        finally
        {
            // On failure the folder is kept: it holds Update.exe's Squirrel-Install.log.
            if (installed) { try { Directory.Delete(temp, true); } catch { } }
        }

        if (!silent)
        {
            try
            {
                string app = Path.Combine(local, "JevDive", "jevdive.exe");
                if (File.Exists(app)) Process.Start(app);
            }
            catch { }
        }
        return 0;
    }

    static void Log(string line)
    {
        try { File.AppendAllText(Path.Combine(Path.GetTempPath(), "jevsetup.log"), DateTime.Now.ToString("HH:mm:ss ") + line + Environment.NewLine); } catch { }
    }

    static void Fail(string message, bool silent)
    {
        Log("fail " + message);
        try { Console.Error.WriteLine(message); } catch { }
        // A silent install has nobody to click the box; it gets the log line instead.
        if (!silent) { try { MessageBox.Show(message, "JevDive Setup", MessageBoxButtons.OK, MessageBoxIcon.Error); } catch { } }
    }

    // The zip starts right after the stub; its central directory and end record tell us where.
    static long FindPayload(string path)
    {
        using (FileStream fs = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read))
        {
            long len = fs.Length;
            int tailLen = (int)Math.Min(len, 66560);
            byte[] tail = new byte[tailLen];
            fs.Seek(len - tailLen, SeekOrigin.Begin);
            ReadFully(fs, tail, tailLen);
            for (int i = tailLen - 22; i >= 0; i--)
            {
                if (tail[i] != 0x50 || tail[i + 1] != 0x4b || tail[i + 2] != 0x05 || tail[i + 3] != 0x06) continue;
                long eocd = len - tailLen + i;
                uint cdSize = BitConverter.ToUInt32(tail, i + 12);
                uint cdOffset = BitConverter.ToUInt32(tail, i + 16);
                long start = eocd - cdSize - cdOffset;
                if (start > 0) return start;
            }
        }
        return -1;
    }

    static void ReadFully(Stream s, byte[] buf, int count)
    {
        int done = 0;
        while (done < count)
        {
            int n = s.Read(buf, done, count - done);
            if (n <= 0) break;
            done += n;
        }
    }
}

// A read-only window over a FileStream so ZipArchive can open the payload inside the exe.
sealed class SubStream : Stream
{
    readonly Stream inner;
    readonly long start;
    readonly long length;
    long position;

    public SubStream(Stream inner, long start, long length) { this.inner = inner; this.start = start; this.length = length; }
    public override bool CanRead { get { return true; } }
    public override bool CanSeek { get { return true; } }
    public override bool CanWrite { get { return false; } }
    public override long Length { get { return length; } }
    public override long Position { get { return position; } set { position = value; } }
    public override void Flush() { }
    public override int Read(byte[] buffer, int offset, int count)
    {
        if (position >= length) return 0;
        long avail = length - position;
        if (count > avail) count = (int)avail;
        inner.Seek(start + position, SeekOrigin.Begin);
        int n = inner.Read(buffer, offset, count);
        position += n;
        return n;
    }
    public override long Seek(long offset, SeekOrigin origin)
    {
        if (origin == SeekOrigin.Begin) position = offset;
        else if (origin == SeekOrigin.Current) position += offset;
        else position = length + offset;
        if (position < 0) position = 0;
        if (position > length) position = length;
        return position;
    }
    public override void SetLength(long value) { throw new NotSupportedException(); }
    public override void Write(byte[] buffer, int offset, int count) { throw new NotSupportedException(); }
}
