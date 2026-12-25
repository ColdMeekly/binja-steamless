# Steamless for Binary Ninja

Opens SteamStub-protected executables already unpacked.

The plugin registers SteamStub as a container format, the way Binary Ninja handles Zip or Gzip. When you open a packed executable, it runs [Steamless](https://github.com/atom0s/Steamless) by atom0s on a temporary copy and loads the result as a normal PE. The file on disk is never modified, and the target program is never run.

## Requirements

- Windows with .NET Framework 4.5.2 or later (included in Windows 10 and 11)
- Binary Ninja 6.0.10905 or later

## Install

Clone into your Binary Ninja plugins folder and restart Binary Ninja:

```powershell
git clone https://github.com/ColdMeekly/binja-steamless "$env:APPDATA\Binary Ninja\plugins\binja-steamless"
```

To check that it loaded, run `'SteamStub' in Transform` in the Python console. The plugin counter on the start page may not include plugins installed this way.

### What gets downloaded

Steamless is not included in this repository. The first time you open a packed file, the plugin downloads the official [v3.1.0.5 release](https://github.com/atom0s/Steamless/releases/tag/v3.1.0.5) from GitHub into `bin/` and refuses to use it unless its SHA-256 is:

```
e3e2d22e098ff3fb359b2876aa2bed9596f0501e6ff588cbffae90a76d2dc4f5
```

To install it yourself, for example on an offline machine, extract that release so that `bin/Steamless.CLI.exe` exists. The plugin then downloads nothing. It does not check the hash of files you put there yourself.

## Use

Open a packed file as usual. There is no menu item.

Details about the packed file are stored in the view and saved in `.bndb` databases:

```python
>>> bv.get_metadata("steamstub")
{'variant': '3.1 (x64)', 'app_id': 1343370, 'drm_flags': 6,
 'original_entry_rva': 11554756, 'packed_entry_rva': 37004048,
 'packed_sha256': 'd6f48a490ab5c631b4a75973ae6bcda64a8db90c16b1ca602fe36b825383750c'}
```

`app_id` and `drm_flags` are only available for variant 3.1 (x64).

### Opening a file without unpacking it

Add `SteamStub` to the `files.container.excludedTransforms` setting, or pass it when loading from a script:

```python
load(path, options={"files.container.excludedTransforms": ["SteamStub"]})
```

### When unpacking fails

The reason is written to the log under `Steamless`, and you get the original packed file. Binary Ninja sometimes shows its container dialog first; choose **Open** to continue.

## Supported variants

The plugin detects every variant Steamless supports: 1.0, 2.0, 2.1, 3.0 and 3.1 for x86, and 3.0 and 3.1 for x64. Only 3.1 (x64) has been tested on real files. Reports about the others are welcome.

## License

The plugin is [MIT licensed](LICENSE). Steamless is a separate project under [CC BY-NC-ND 4.0](https://creativecommons.org/licenses/by-nc-nd/4.0/), which does not allow commercial use.

This project is not affiliated with Valve, Vector 35 or atom0s. Use it only on software you are allowed to analyze.
