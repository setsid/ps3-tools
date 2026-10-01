## PS3 Tools 1.4.5

Black Ops II now warns about mods in EBOOT.BIN, and will not patch a modified one.

- **Mods and EBOOT.BIN.** The Black Ops II fix changes EBOOT.BIN. If you have mods installed, put the original stock EBOOT.BIN back on the console first, patch it with this tool, then add your mods back to the patched EBOOT.BIN
- A modified EBOOT.BIN is refused. It is caught by comparing it with t6_ps3f.self, which is the same binary, and a pair that differs anywhere other than the fix is left alone

### Download

`ps3-tools-1.4.5.exe`

sha256 `SHA256_HERE`

Get-FileHash .\ps3-tools-1.4.5.exe -Algorithm SHA256

### Legal

Not affiliated with or endorsed by Activision, Treyarch, Infinity Ward or Sony. All trademarks are the property of their respective owners.

Every reasonable step has been taken to make this software safe but no guarantee is given. Use it at your own risk. The app backs up the files it modifies. Keep your own backups as well.
