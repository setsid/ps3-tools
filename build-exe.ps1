$ErrorActionPreference = "Stop"

$PyInstallerVersion = "6.22.3"

$root = Split-Path -Parent $MyInvocation.MyCommand.Definition
Push-Location $root

try {
    $required = @(
        "ps3-tools.py",
        "make-icon.py",
        "ps3diag\__init__.py",
        "ps3diag\transport.py",
        "ps3tools\__init__.py",
        "ps3tools\titles.py",
        "ps3tools\keysmith\__init__.py",
        "ps3tools\keysmith\data\keys",
        "tools\patchers\patch-bo1.py",
        "tools\patchers\patch-bo2.py",
        "tools\patchers\patch-mw3.py",
        "certs\scei-dnas-root-05.pem"
    )
    foreach ($item in $required) {
        if (-not (Test-Path -LiteralPath $item)) {
            if ($item -like "ps3tools\keysmith\*") {
                throw @"
Missing $item.

keysmith is this program's own SELF handling and its keyset lives inside the
package. A checkout missing it cannot decrypt or re-sign anything.
"@
            }
            throw "Missing $item."
        }
    }

    $revisions = @{ "0019" = "Modern Warfare 3";
                    "001C" = "Black Ops II";
                    "0010" = "Black Ops 1" }
    foreach ($revision in $revisions.Keys) {
        if (-not (Select-String -LiteralPath "ps3tools\keysmith\data\keys" -Pattern "^revision=$revision" -Quiet)) {
            throw "ps3tools\keysmith\data\keys has no revision $revision entry, so it cannot handle $($revisions[$revision])."
        }
    }

    $installed = (python -m PyInstaller --version 2>$null)
    if ($LASTEXITCODE -ne 0) {
        throw "PyInstaller is not installed. Run: pip install pyinstaller==$PyInstallerVersion"
    }
    if ($installed.Trim() -ne $PyInstallerVersion) {
        throw ("PyInstaller $($installed.Trim()) is installed but this build " +
               "is pinned to $PyInstallerVersion. Either run: pip install " +
               "pyinstaller==$PyInstallerVersion, or change " +
               "`$PyInstallerVersion at the top of this script if you are " +
               "deliberately moving the pin.")
    }

    $fingerprint = (python -c "import sys; sys.path.insert(0, '.'); from ps3tools import updates; print(updates.certificate_fingerprint('certs/scei-dnas-root-05.pem'))" 2>$null)
    if ($LASTEXITCODE -ne 0) {
        throw "certs\scei-dnas-root-05.pem could not be read as a certificate. See certs\README.md."
    }
    $expected = (python -c "import sys; sys.path.insert(0, '.'); from ps3tools import updates; print(updates.CERT_SHA256)")
    if ($fingerprint.Trim() -ne $expected.Trim()) {
        throw ("The bundled root is not the expected certificate.`n`n" +
               "  expected  $($expected.Trim())`n" +
               "  found     $($fingerprint.Trim())`n`n" +
               "That should be SCEI DNAS Root 05, self-signed, CN=SCEI DNAS " +
               "Root 05. Do not build with a substituted certificate.")
    }

    python -c "import PySide6" 2>$null
    if ($LASTEXITCODE -ne 0) {
        throw "PySide6 is not installed. Run: pip install PySide6==6.8.1"
    }

    if (-not ((Test-Path -LiteralPath "icon.ico") -and (Test-Path -LiteralPath "icon.png"))) {
        python make-icon.py
        if ($LASTEXITCODE -ne 0) {
            throw "make-icon.py exited $LASTEXITCODE."
        }
    }

    $hidden = @(
        "ps3diag.rules",
        "ps3diag.rules.engine",
        "ps3diag.rules.builtin",
        "ps3diag.rules.inference",
        "ps3diag.rules.storage_rules",
        "ps3diag.rules.games_rules",
        "ps3diag.rules.system_rules",
        "ps3diag.patchstate",
        "ps3diag.psnsafety",
        "ps3diag.isoid",
        "ps3diag.isoreader",
        "ps3tools.screens",
        "ps3tools.screens.diagnostics",
        "ps3tools.screens.patcher",
        "ps3tools.screens.about",
        "ps3tools.screens.gameupdates",
        "ps3tools.screens.installpkg",
        "ps3tools.screens.saves",
        "ps3tools.screens.transfer",
        "ps3tools.transfer",
        "ps3tools.updates",
        "ps3tools.consoleactions",
        "ps3tools.savedata",
        "ps3tools.shell.icons",
        "ps3tools.shell.updatebanner",
        "ps3tools.update",
        "ps3tools.crashreport"
    )

    $version = (python -c "import sys; sys.path.insert(0, '.'); from ps3diag import VERSION; print(VERSION)")
    if ($LASTEXITCODE -ne 0 -or -not $version) {
        throw "Could not read VERSION from ps3diag/__init__.py."
    }
    $version = $version.Trim()
    $name = "ps3-tools-$version"

    $arguments = @(
        "--onefile", "--windowed", "--name", $name,
        "--icon", "icon.ico",
        "--paths", ".",
        "--add-data", "icon.ico;.",
        "--add-data", "icon.png;.",
        "--add-data", "logo.png;.",
        "--add-data", "ps3tools\keysmith\data;ps3tools/keysmith/data",
        "--add-data", "tools\patchers;tools/patchers",
        "--add-data", "certs;certs",
        "--exclude-module", "PyQt5",
        "--exclude-module", "PyQt6",
        "--exclude-module", "tkinter",
        "--exclude-module", "matplotlib"
    )
    foreach ($module in $hidden) {
        $arguments += @("--hidden-import", $module)
    }
    python -m PyInstaller @arguments ps3-tools.py

    if ($LASTEXITCODE -ne 0) {
        throw "PyInstaller exited $LASTEXITCODE."
    }

    Write-Host ""
    Write-Host "Built dist\$name.exe"
    Write-Host "The program writes its settings and its output beside itself,"
    Write-Host "so do not put it in Program Files."
}
finally {
    Pop-Location
}
