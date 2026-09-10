// 사용자용 설치 프로그램 스텁 (C# 5 / .NET Framework 4.x, Windows 10/11 내장 csc.exe 로 컴파일)
// - 매니페스트로 관리자 권한을 요청한다.
// - 자기 파일 끝에 붙은 payload.zip(드라이버+설정+설치 스크립트)을 임시 폴더에 풀고 install.cmd 를 실행한다.
// - 생성기(app.py)는 포함하지 않는다.
using System;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Text;

[assembly: AssemblyTitle("Printer One-Click Installer")]
[assembly: AssemblyDescription("Printer driver one-click installer")]
[assembly: AssemblyProduct("PrinterOneClick")]
[assembly: AssemblyVersion("1.0.0.0")]
[assembly: AssemblyFileVersion("1.0.0.0")]

namespace PrinterOneClick
{
    internal static class Program
    {
        // 트레일러: [payload bytes][8 bytes little-endian length][16 bytes magic]
        private static readonly byte[] Magic = Encoding.ASCII.GetBytes("PRT1CLICKPAYLOAD");

        private static int Main(string[] args)
        {
            try { Console.OutputEncoding = Encoding.UTF8; } catch { }
            Console.Title = "Printer One-Click Installer";
            Console.WriteLine("==============================================");
            Console.WriteLine("  Printer One-Click Installer");
            Console.WriteLine("==============================================");

            string exePath = Process.GetCurrentProcess().MainModule.FileName;
            string tempRoot = Path.Combine(Path.GetTempPath(), "PrinterOneClick_" + Guid.NewGuid().ToString("N").Substring(0, 8));
            int rc = 1;
            bool quiet = false;
            foreach (string a in args) { if (a.Equals("/quiet", StringComparison.OrdinalIgnoreCase) || a.Equals("--quiet", StringComparison.OrdinalIgnoreCase)) quiet = true; }
            try
            {
                Directory.CreateDirectory(tempRoot);
                Console.WriteLine("[1/3] Extracting package ...");
                string zipPath = Path.Combine(tempRoot, "payload.zip");
                ExtractPayload(exePath, zipPath);
                ZipFile.ExtractToDirectory(zipPath, tempRoot);
                File.Delete(zipPath);

                string cmd = Path.Combine(tempRoot, "install.cmd");
                if (!File.Exists(cmd)) throw new FileNotFoundException("install.cmd not found in package");

                Console.WriteLine("[2/3] Running installer ...");
                Console.WriteLine();
                ProcessStartInfo psi = new ProcessStartInfo();
                psi.FileName = Environment.ExpandEnvironmentVariables("%SystemRoot%\\System32\\cmd.exe");
                psi.Arguments = "/c \"\"" + cmd + "\" " + JoinArgs(args) + "\"";
                psi.WorkingDirectory = tempRoot;
                psi.UseShellExecute = false;
                psi.CreateNoWindow = false;
                using (Process p = Process.Start(psi))
                {
                    p.WaitForExit();
                    rc = p.ExitCode;
                }
                Console.WriteLine();
                Console.WriteLine("[3/3] Finished with code " + rc);
            }
            catch (Exception ex)
            {
                Console.WriteLine();
                Console.WriteLine("ERROR: " + ex.Message);
                rc = 99;
            }
            finally
            {
                try { Directory.Delete(tempRoot, true); } catch { }
            }
            if (!quiet)
            {
                Console.WriteLine();
                Console.WriteLine("Press any key to close this window ...");
                try { Console.ReadKey(true); } catch { }
            }
            return rc;
        }

        private static string JoinArgs(string[] args)
        {
            StringBuilder sb = new StringBuilder();
            foreach (string a in args)
            {
                if (sb.Length > 0) sb.Append(' ');
                if (a.Length == 0 || a.IndexOf(' ') >= 0 || a.IndexOf('"') >= 0)
                    sb.Append('"').Append(a.Replace("\"", "\\\"")).Append('"');
                else
                    sb.Append(a);
            }
            return sb.ToString();
        }

        private static void ExtractPayload(string exePath, string zipPath)
        {
            using (FileStream fs = new FileStream(exePath, FileMode.Open, FileAccess.Read, FileShare.Read))
            {
                long trailer = 8 + Magic.Length;
                if (fs.Length < trailer + 22) throw new InvalidDataException("No payload attached");
                fs.Seek(-trailer, SeekOrigin.End);
                byte[] lenBytes = new byte[8];
                ReadFully(fs, lenBytes, 8);
                byte[] magic = new byte[Magic.Length];
                ReadFully(fs, magic, Magic.Length);
                for (int i = 0; i < Magic.Length; i++)
                    if (magic[i] != Magic[i]) throw new InvalidDataException("Payload signature mismatch");
                long len = BitConverter.ToInt64(lenBytes, 0);
                if (len <= 0 || len > fs.Length - trailer) throw new InvalidDataException("Bad payload length");
                fs.Seek(-(trailer + len), SeekOrigin.End);
                using (FileStream o = new FileStream(zipPath, FileMode.Create, FileAccess.Write))
                {
                    byte[] buf = new byte[1 << 20];
                    long remaining = len;
                    while (remaining > 0)
                    {
                        int n = fs.Read(buf, 0, (int)Math.Min(buf.Length, remaining));
                        if (n <= 0) throw new EndOfStreamException();
                        o.Write(buf, 0, n);
                        remaining -= n;
                    }
                }
            }
        }

        private static void ReadFully(Stream s, byte[] buf, int count)
        {
            int off = 0;
            while (off < count)
            {
                int n = s.Read(buf, off, count - off);
                if (n <= 0) throw new EndOfStreamException();
                off += n;
            }
        }
    }
}
