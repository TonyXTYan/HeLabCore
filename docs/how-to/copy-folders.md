# Copy or move a run to another drive

**Copy to…** copies a folder, with its subfolders, and checks every file. **Move to…** does the same, then has what HeLab
cached of the run follow it. Use them to put a run on an archive drive, or to bring one back.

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
  dates is refused. One that rounds them to 2 s (FAT32) is accepted, and Window › Copies says so.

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
has gone bad since. It also says, apart from that, if a file's date changed (a raw file's date is its shot's time) or a file was added: the
copied contents are whole then, but the folder may load with other shot times or more shots. **Remove from list** touches no folder.

## Move a folder

**Move to…** is beside Copy to…, in the right-click and File menus. It never deletes or renames the folder it moves:

1. HeLab copies the folder and checks every file, as above.
2. It compares the copy with what it cached of the folder. If all the files match, the cached data, saved results, flags
   and constants of each run now belong to the copy, which loads at once. If anything differs, they stay with the
   original and Window › Copies says which file differs.
3. The original is still where it was. To finish the move, [mark it](#mark-the-original-as-deletable), then delete it yourself.

Good to know:

- The destination has to be in a [data root](data-root.md), or HeLab caches nothing there. The dialog says so before you start.
- Constants set on a folder **above** the run stay on that folder. If the run's analyses used them, Window › Copies says which folder they
  are on, so that you can set them on the new one.
- If the new folder already has flags, constants or choices of its own that differ from the original's, each folder keeps its own, and
  Window › Copies says which.
- A file's date is compared too. On a drive that rounds dates (FAT, exFAT), HeLab reads whole files to compare them, which takes longer.
- If you load the original again, HeLab reads its files again.

**Move cached data** in Window › Copies does step 2 for any finished copy: one made with Copy to…, or one whose cached data couldn't
follow at the time.

To move a run on the same drive, renaming it in Finder or Explorer is quicker. Then use Settings › Cache › **Find moved runs…** to point
its cached data at the new folder.

## Mark the original as deletable

HeLab never deletes a run. Once two copies or zips are finished, it can rename the original so that you know it may go:

1. In **Window › Copies**, select the copy and press **Mark original…**.
2. Type the folder's name to confirm.

HeLab then reads the copies again from their drives, and then every file of the original, and compares the contents, names and dates with what was
copied. So it takes about as long as copying did. Only if everything matches does it rename the original, for example to `run_042 (deletable)`. If a
file changed, even one that kept its size and date, was added or can't be read, the original stays as it is and the window says why.
**Undo mark**, on any of the folder's copies in the list, gives the folder its name back. It works after HeLab or the computer stopped partway
through marking too: the folder is always whole, under one of the two names. Deleting it is up to you, in Finder or Explorer.

HeLab asks for **two** checked copies besides the original, and the window you type the name in says how many there are and where. Copies and
zips of the whole folder both count, if their drives are connected: each is read back whole at that moment, with its files' dates. Put them on
different drives, since HeLab counts places and copies on one drive are lost together. The setting `copies_before_deletable` changes how many are
needed, never fewer than one. A zip that leaves out a kind of file never counts, nor does a copy whose files' dates changed or that has shots added. A copied
folder on a drive that rounds dates to 1 or 2 s (FAT32, HFS+) doesn't count either, since only the original has its shots' exact times; a zip there
keeps them. One place reached by two paths, such as a share connected twice, counts once.

## When it isn't offered

A folder can't be copied while Live follows it, or while it is being converted, in any tab. This includes
folders inside it and folders that hold it. Live and conversions wait for a copy in the same way.

HeLab can't see another computer writing to the folder. If a file changed in the last 10 minutes it says so, and the
button becomes **Copy anyway**. A file dated ahead of this computer's clock is never copied, because HeLab can't tell whether it is
still being written: set the clock that is wrong, or wait until that time has passed.
