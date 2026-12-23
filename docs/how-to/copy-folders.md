# Copy a run to another drive

**Copy to…** copies a folder, with its subfolders, and checks every file. Use it to put a run on an
archive drive, or to bring one back.

## Copy a folder

1. Right-click the folder in the tree › **Copy to…**, or select it and use File › **Copy “…” to…**.
2. Type or choose the folder it goes **into**. HeLab looks at both and says how many files there are, their size
   and the free space.
3. Change the copy's name if you want to, then press **Copy**.

The copy runs in the background. It gives way to everything else HeLab reads: it pauses while you browse, load a
folder or follow one live, and only one copy runs at a time.

## What HeLab checks

- Each file's SHA-256 is worked out as it is read, then the file is **read back from the destination** and compared. HeLab
  asks your computer not to answer from memory. A network share's server or a drive's own memory still
  might: **Check again** later reads the copy once more.
- The original is listed again at the end. If a file was added, removed or changed meanwhile, the copy stops.
- Each file keeps its modified date, since a raw file's date is when its shot was taken. A drive that keeps no
  dates is refused. One that rounds them to 2 s (FAT, exFAT) is accepted, and Window › Copies says so.

The original is only read. Nothing at the destination is replaced or merged: if the name is taken, choose
another. Until every check has passed, the copy has a name of HeLab's own, `.run_042.helab-moving`, so a part of a
run never looks like the run.

What isn't copied: `.DS_Store`, `Thumbs.db` and other files the system makes, permissions, tags, and links. A folder with a link in it
isn't copied at all, because the copy wouldn't be the same folder.

## If it stops

**Window › Copies** lists every copy made on this computer, also after a restart. A cancelled copy, a full disk, an
unplugged drive or a crash leaves an unfinished one:

- **Resume** goes on with it. Files already copied are kept, and all of them are read back at the end.
- **Discard…** deletes the unfinished copy, and only that.

For a finished copy, **Check again** reads all its files and compares them with what was copied, which shows if a drive
has gone bad since. **Remove from list** touches no folder.

## Mark the original as deletable

HeLab never deletes a run. Once a copy or a zip is finished, it can rename the original so that you know it may go:

1. In **Window › Copies**, select the copy and press **Mark original…**.
2. Type the folder's name to confirm.

HeLab then reads the copy again from its drive and compares the original with what was copied, file by file. Only if everything matches does it rename the
original, for example to `run_042 (deletable)`. If a file changed, was added or can't be read, the original stays as it is and the window says why.
**Undo mark** gives the folder its name back. Deleting it is up to you, in Finder or Explorer.

One checked copy is enough unless you ask for more: the setting `copies_before_deletable` is how many must be read back whole at that moment. Copies and
zips of the whole folder both count, wherever they are, if their drives are connected. A zip that leaves out a kind of file never
counts.

## When it isn't offered

A folder can't be copied while Live follows it, or while it is being converted, in any tab. This includes
folders inside it and folders that hold it. Live and conversions wait for a copy in the same way.

HeLab can't see another computer writing to the folder. If a file changed in the last 10 minutes it says so, and the
button becomes **Copy anyway**.
