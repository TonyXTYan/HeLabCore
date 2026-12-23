# Open a zipped run

HeLab reads a `.zip` file as a folder: it shows in the folder tree with its subfolders, and its shots load, plot and convert
without unpacking anything.

- **Select it** like any folder. A zip of the folder itself, as Finder, Explorer and most tools make it, holds that folder inside:
  open the zip, then the folder.
- **Loaded data is cached** like a folder's, so the next time is as quick. A zip has a cache of its own, separate from the
  folder it was made from.
- **HeLab never writes into a zip.** TXY files converted from its raw files go to HeLab's cache or temp folder,
  not beside the raw files, and Live isn't offered.

HeLab reads files stored in a zip with Store, Deflate, bzip2, LZMA or Zstandard compression. It can't read encrypted zips, or a zip
inside another.

## Shot times

A raw file's modified date is its shot's time. How exact it is inside a zip depends on the tool that made it:

| The zip has | Dates are | Made by, for example |
|---|---|---|
| HeLab's own index, `helab-manifest.json`, at its top or in the run's folder | exact | HeLab |
| Windows' date field | to 0.0000001 s | 7-Zip on Windows |
| the Unix date field | to 1 s | the `zip` command on macOS and Linux |
| only zip's own date | to 2 s, in the time zone of the computer that made it | Python scripts, some Windows tools |

For the last kind, HeLab takes the time as this computer's. Opened in another time zone, its shot times are off by the
difference.

## If a zip is damaged

Each file in a zip has a checksum. A shot whose file doesn't match it is left out, and HeLab says so; the others load. A zip that was cut
short, for example by a copy that stopped, can't be opened at all, because the list of its files is at its end. While a zip is still being
copied, HeLab says so: try again once the copy has finished.

HeLab never opens anything outside the zip, whatever the names in it say. A file whose name this computer can't use, such as `aux.txt` on Windows,
isn't shown. If it is a shot's file, HeLab refuses the zip and names it. It does the same for a shot that the zip holds only as a link to a file
elsewhere.

If somebody took files out of a zip that HeLab packed, it opens with what is left and nothing says so. **Check again** in Window › Copies compares
the zip with its index.
