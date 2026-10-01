import os
import shutil
import subprocess

REPO = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
BUNDLED = os.path.join(REPO, "tools", "scetool")
EXTRA_DLL = os.path.join(os.path.expanduser("~"), "bo1-BLES01031",
                         "msvcr100.dll")


class NoScetool(Exception):
    pass


class Scetool:
    def __init__(self, workdir):
        self.workdir = workdir
        self.exe = os.path.join(workdir, "scetool.exe")
        os.makedirs(os.path.join(workdir, "data"), exist_ok=True)
        if not os.path.isfile(os.path.join(BUNDLED, "scetool.exe")):
            raise NoScetool(f"no scetool.exe under {BUNDLED}")
        for name in ("scetool.exe", "zlib1.dll"):
            source = os.path.join(BUNDLED, name)
            if os.path.isfile(source):
                shutil.copy2(source, workdir)
        if os.path.isfile(EXTRA_DLL):
            shutil.copy2(EXTRA_DLL, workdir)
        for name in os.listdir(os.path.join(BUNDLED, "data")):
            shutil.copy2(os.path.join(BUNDLED, "data", name),
                         os.path.join(workdir, "data", name))
        os.chmod(self.exe, 0o755)

    def runnable(self):
        try:
            self.run(["-h"])
            return True
        except Exception:                                   # noqa: BLE001
            return False

    def run(self, args, timeout=600):
        result = subprocess.run([self.exe] + list(args), cwd=self.workdir,
                                stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, timeout=timeout)
        return result.stdout.decode("utf-8", "replace")

    def bring_in(self, path, name=""):
        name = name or os.path.basename(path).replace(" ", "_")
        shutil.copy2(path, os.path.join(self.workdir, name))
        return name

    def info(self, name, klicensee=""):
        args = ["-i", name]
        if klicensee:
            args = ["-l", klicensee] + args
        return self.run(args)

    def decrypt(self, name, out_name, klicensee=""):
        args = ["-d", name, out_name]
        if klicensee:
            args = ["-l", klicensee] + args
        text = self.run(args)
        return os.path.join(self.workdir, out_name), text
