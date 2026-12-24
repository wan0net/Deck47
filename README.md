# Deck47

**Experimental public beta · not yet tested on Steam Deck hardware.** [Download deck47.py](https://github.com/wan0net/Deck47/releases/download/v0.1.0-beta.1/deck47.py) and save it in Downloads. In Desktop Mode, open Konsole and run `python3 ~/Downloads/deck47.py`. Select your game and start with `check`, which makes no changes.

Deck47 helps install and roll back Mulderland’s enhancement packs for four classic Steam Hitman games. It verifies the pack download, launches the Windows installer through Protontricks, and sets the widescreen fix to 1280 × 800 with a 60 FPS limit in dgVoodoo.

| Steam app ID | Game |
| --- | --- |
| `6900` | Hitman: Codename 47 |
| `6850` | Hitman 2: Silent Assassin |
| `247430` | Hitman: Contracts |
| `6860` | Hitman: Blood Money |

## Prerequisites

- Steam Deck in Desktop Mode with Python 3.8 or newer. Deck47 is a standalone script that uses only the Python standard library.
- A supported game installed through Steam. Launch it once with Proton to initialize its compatibility prefix, then close it.
- Native Protontricks or the Protontricks Flatpak for installation. [Protontricks setup](https://github.com/Matoking/protontricks)
- Free space for the installer, a full copy of the game on the Steam library’s drive, and any working copies you retain. Installation requires internet access for the pack and any dependencies it retrieves.

## Usage

Open a terminal in the directory containing `deck47.py`. Run it without arguments to choose a game and action from the menus.

```sh
python3 deck47.py
```

Commands without `--game` use Codename 47, app ID `6900`.

```sh
python3 deck47.py check
python3 deck47.py install
python3 deck47.py restore
```

Pass the same app ID for each operation on another game.

```sh
python3 deck47.py check --game 247430
python3 deck47.py install --game 247430
python3 deck47.py restore --game 247430
```

`check` locates the game from its Steam manifest, checks that Proton is initialized and the game is closed, and reports any original backup. Deck47 checks standard Steam library locations and libraries listed in Steam’s configuration, including microSD libraries.

`install` downloads the pinned enhancement pack from MulderLoad 26.12.1 and verifies its SHA-256. In the wizard, use the Wine destination printed by Deck47, keep the Direct3D and x1 defaults, and untick **Launch MulderConfig** before finishing. Deck47 verifies the expected files afterward. The Silent Assassin pack may downgrade the game from version 1.02 to 1.01.

`restore` reactivates the original game folder and preserves the current folder in a hidden `.deck47-retained-*` directory alongside it. It works without an initialized Proton prefix or Protontricks. If installation or verification fails after the game folder has been swapped, Deck47 attempts the same rollback automatically. Codename 47 keeps the original `.deck47-original` backup suffix. The other games use `.deck47-original-APPID`.

## Risks and testing

- Installation runs a third-party Windows EXE that can download and run dependencies. The pinned hash covers the pack EXE. Proton and Flatpak provide no sandbox guarantee for this workflow.
- Rollback covers the game folder only. Installer changes to the Proton prefix and other locations can persist. Deck47 retains the displaced game folder, including any saves inside it, and does not merge saves. Back up important saves separately before installing.
- A direct check of the Codename 47 widescreen fix link returned a GitHub 404. The fallback mirrors could not be verified over TLS. A successful pack download alone does not establish that the installer can retrieve its dependencies.
- The test suite simulates installation, verification, rollback, and restore locally. The four-game workflow has yet to be tested on Steam Deck hardware, and the suite does not execute the real installers.

Run the local suite with `python3 -B -m unittest -v`.

## Credits and license

- Mulderland for the enhancement packs. [MulderLoad 26.12.1](https://github.com/Mulderland/MulderLoad/releases/tag/26.12.1)
- AlphaYellow for the Codename 47 widescreen fix, nemesis2000 for the other three widescreen fixes, and ThirteenAG and contributors for [Ultimate ASI Loader](https://github.com/ThirteenAG/Ultimate-ASI-Loader).
- Dege for dgVoodoo2 and elishacloud and contributors for DxWrapper. [dgVoodoo2](https://dege.freeweb.hu/dgVoodoo2/dgVoodoo2/) · [DxWrapper](https://github.com/elishacloud/dxwrapper)
- Matoking and contributors for Protontricks. [Protontricks](https://github.com/Matoking/protontricks)

Deck47 is released under the [MIT License](LICENSE). The games, enhancement packs, and their dependencies are separate projects under their respective terms.
