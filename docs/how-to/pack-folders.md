# Pack a run into a zip

**Pack into zip…** makes one zip of a folder, with its subfolders, and checks every file in it. A run is thousands of small
files; as one zip it is smaller, quicker to copy, and HeLab [opens it like a folder](zip-folders.md).

## Pack a folder

1. Right-click the folder in the tree › **Pack into zip…**, or select it and use File › **Pack “…” into Zip…**.
2. Choose the folder the zip goes **into**, on any drive, and its name.
3. Choose a **preset** ([measured on your own files](#compare-the-settings-on-your-own-run)) or the **compression**, and leave
   out kinds of files if you want to.
4. Press **Pack**.

It runs in the background, like [a copy](copy-folders.md): one at a time, pausing while HeLab lists, loads or follows folders,
and listed in **Window › Copies** with Cancel, Resume, Discard and Check again. It uses up to half of the computer's cores.

The folder is only read and stays where it is. Nothing is packed unless you ask for it.

## Which compression

| Method | Opens in | Good for |
|---|---|---|
| Deflate (1 to 9) | Windows Explorer, macOS, 7-Zip, nearly everything | the usual choice (6) |
| Store | the same | no compression: a drive much faster than the computer |
| Zstandard (1 to 19) | HeLab, 7-Zip from version 24.01 | quick to pack and to read |
| bzip2 (1 to 9), LZMA (0 to 9) | HeLab, 7-Zip | small, but slow to pack and to read |

HeLab's tests open Store and Deflate zips with Windows Explorer's zip folders, PowerShell, Windows' `tar`, macOS's `ditto`,
`unzip` and 7-Zip. MATLAB's own `unzip` hasn't been tried. The other methods are standard zip ones too, but Explorer and
macOS may not open them.

A file that compression wouldn't make smaller is stored as it is.

Names stay as they are. Windows can't use some that macOS and Linux allow, such as a folder called `14:30` or `aux`: HeLab opens a zip with such a
shot folder on macOS and Linux, and refuses it on Windows.

## Compare the settings on your own run

How small and how fast each method is depends on the files, the computer and the drive. **Compare…**, beside the presets, measures
it:

1. Choose the folder to **test on**, on the drive your zips go to, and how much of the run to use (64 MB, or MiB on Windows, is usually enough).
2. Press **Compare**. HeLab reads files evenly spaced through the run, mixes them so that a slow method that stops early still measures every kind, packs them with each method, writes each test zip to the drive, reads it back and
   deletes it. It takes one to three minutes. The run is only read.
3. Look at the table: each method's size, packing and reading speed, and what the whole run would take.
4. Choose which preset packing uses, and press **Save presets**.

| Preset | Picks |
|---|---|
| Smallest zip | the best ratio |
| Fastest to pack | the most data per second into the zip, on as many cores as packing uses |
| Fastest to read | the most data per second out of it, on one core, as loading a run does |

Differences too small to mean anything don't decide: within 5% in speed the smaller zip wins, and within 0.5% in size the one that packs quicker.
Store is measured for comparison but is never a preset, since it compresses nothing; you can still choose it by hand.
The presets keep to methods that Explorer and macOS open, unless you untick that.

HeLab asks the computer to read the test zips from the drive, not from memory. A network share's server or a drive's own memory
may still make reading look faster than it is. For steady numbers, let nothing else use the computer or the drive.

## What HeLab checks

- Each file's SHA-256 is worked out as it is read. The finished zip is then read back from the drive, and every file unpacked and compared.
- The folder is listed again at the end. If a file was added, removed or changed meanwhile, the pack stops.
- Only then does the zip get its name. If the name is taken, HeLab stops: it never replaces a file.

HeLab adds its index, `helab-manifest.json`, to the zip: every file's name, size, exact date and SHA-256. The dates are the shot times, which a zip
alone keeps only to 2 s.

If you leave out a kind of file, the zip isn't the whole folder. HeLab says so in the dialog and in Window › Copies.

## If it stops

A cancelled pack, a full disk or an unplugged drive leaves an unfinished zip under a name of HeLab's own. **Resume** goes on after the last
file it finished; **Discard…** deletes it. FAT32 drives can't hold a file above 4 GB.
