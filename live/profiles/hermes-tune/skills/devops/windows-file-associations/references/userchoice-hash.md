# UserChoice: why it is hard to set, and the one way that works

## What the key is

`HKCU\Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\<ext>\UserChoice` holds
`ProgId` + `Hash`. Explorer prefers it over every HKCR default. The `Hash` is derived from
extension + user SID + ProgId + the key's last-write time (truncated to the minute) + a constant
"User Experience" string, so a ProgId written without a matching hash is discarded and Windows falls
back to prompting or to nothing.

## Rules that save time

- **Deleting is not an option.** The key is ACL-protected: `Remove-Item` reports the subkey does not
exist, `reg delete` reports *Access is denied*, and an elevated delete is simply rewritten by Explorer
when it shuts down (it flushes its cached association). Do not spend rounds on delete/restart loops.
- **Write ProgId + valid hash.** `Set-FTA` from PS-SFTA (DanysysTeam/PS-SFTA, `SFTA.ps1`) does the whole
  job: removes the key, writes Hash then ProgId, and writes the required `OpenWithProgids`/toast entries.
  Usage: `Import-Module <path>\SFTA.ps1 -Force; Set-FTA -ProgId 'VLC.mp4.Document' -Extension '.mp4'`;
  verify with `Get-FTA .mp4`. AppX ProgIds work too (`Set-FTA -ProgId 'AppX43hnx…' -Extension '.webp'`
  sets Photos for WebP).
- **If you must touch the ACL yourself** (e.g. to read or repair a key before handing it to a writer),
  run elevated and: open with `TakeOwnership`, `SetOwner(currentUser)`, reopen with `ChangePermissions`,
  `SetAccessRule(FullControl)`. Only after that do `SetValue`/`DeleteSubKeyTree` succeed.
- **A hand-transcribed hash is a trap.** The algorithm is public (mozilla-central
  `browser/components/shell/WindowsUserChoice.cpp`: MD5 over the UTF-16LE string incl. its terminator,
  then a two-lane 32-bit scramble with `WordSwap`, first 8 bytes base64). A faithful-looking Python
  transcription failed validation against four keys Windows itself had written — do not ship a computed
  hash you could not validate; hand the write to PS-SFTA instead.
- **Validate empirically, always.** The only proof is a real open: `Start-Process <file>` must spawn the
  expected executable (`vlc`, `Photos`). Registry state that "looks right" and a `Get-FTA` answer are
  necessary but not sufficient.
