#!/usr/bin/env python3
"""Interactive Steam Deck installer for four classic Hitman games."""
import argparse
from contextlib import contextmanager
from dataclasses import dataclass
import fcntl
import hashlib
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from types import MappingProxyType
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, build_opener


class DeckError(Exception):
    pass


@dataclass(frozen=True)
class GameProfile:
    appid: str
    title: str
    slug: str
    sha256: str
    executable: str
    mod_files: tuple
    widescreen_ini: str
    warning: str = ''

    @property
    def required_files(self):
        return self.mod_files + (self.widescreen_ini, 'dgVoodoo.conf')

    @property
    def url(self):
        return ('https://github.com/Mulderland/MulderLoad/releases/download/26.12.1/'
                f'hitman-{self.slug}-enhancement-pack.exe')


DEFAULT_GAME = GameProfile(
    '6900', 'Hitman: Codename 47', 'codename-47',
    'c482c2e500a814ae246bb38f8acf15a525850771ffcedad0a6145336da3eb6a1',
    'Hitman.exe', ('dsound.dll', 'DDraw.dll', 'D3DImm.dll',
                   'scripts/HitmanCodename47WidescreenFix.asi'),
    'scripts/HitmanCodename47WidescreenFix.ini',
)
PROFILES = MappingProxyType({profile.appid: profile for profile in (
    DEFAULT_GAME,
    GameProfile(
        '6850', 'Hitman 2: Silent Assassin', '2-silent-assassin',
        '49e0df878c5b59bec313e9456ea24fce2dde9fae978b8ab56c4f7ca9e1646fb8',
        'hitman2.exe', ('d3d8.dll', 'd3d8Hooked.dll', 'scripts/h2w.asi'), 'scripts/h2.ini',
        'The Silent Assassin pack may downgrade the game from version 1.02 to 1.01.',
    ),
    GameProfile(
        '247430', 'Hitman: Contracts', 'contracts',
        'f985e8e552ae82fd12a7b8b8e5b5db801329a9b2dbe1429bf5965c6cc8725428',
        'HitmanContracts.exe', ('d3d8.dll', 'd3d8Hooked.dll', 'scripts/h3w.asi'),
        'scripts/h3.ini',
    ),
    GameProfile(
        '6860', 'Hitman: Blood Money', 'blood-money',
        '21ca990d40fe6eed80ff2e247d12569d3491b3caa507d3331e0c4df55400ef11',
        'HitmanBloodMoney.exe', ('d3d9.dll', 'dxwrapper.dll', 'dxwrapper.ini',
                               'd3d9_dgVoodoo2.dll', 'scripts/h4w.dll'), 'scripts/h4.ini',
    ),
)})


def safe(path):
    if not path.is_absolute() or '..' in path.parts:
        raise DeckError(f'Unsafe path: {path}')
    for part in (*reversed(path.parents), path):
        if part.is_symlink():
            raise DeckError(f'Symlink refused: {part}')
    return path


def vdf(path):
    source = safe(path).read_text(encoding='utf-8-sig')
    tokens = re.finditer(r'\s+|//[^\n]*|"((?:\\.|[^"\\])*)"|[{}]|.', source)
    stack = [{}]
    key = None
    for match in tokens:
        token = match[0]
        if token.isspace() or token.startswith('//'):
            continue
        if token == '}' and key is None and len(stack) > 1:
            stack.pop()
        elif token == '{' and key is not None:
            child = {}
            stack[-1][key] = child
            stack.append(child)
            key = None
        elif match[1] is not None:
            value = re.sub(r'\\(["\\])', r'\1', match[1])
            if key is None:
                key = value.casefold()
                if key in stack[-1]:
                    raise DeckError(f'Duplicate VDF key in {path}: {value}')
            else:
                stack[-1][key] = value
                key = None
        else:
            raise DeckError(f'Malformed VDF: {path}')
    if key is not None or len(stack) != 1:
        raise DeckError(f'Incomplete VDF: {path}')
    return stack[0]


def discover(home, media, restoring=False, *, profile=DEFAULT_GAME):
    internal = [home / '.local/share/Steam',
                home / '.var/app/com.valvesoftware.Steam/.local/share/Steam']
    libraries = set(internal)
    for root in internal:
        folders = safe(root / 'steamapps/libraryfolders.vdf')
        if folders.is_file():
            entries = vdf(folders).get('libraryfolders')
            if not isinstance(entries, dict):
                raise DeckError(f'Invalid libraryfolders: {folders}')
            listed = set()
            for index, entry in entries.items():
                if not index.isdecimal():
                    continue
                value = entry.get('path') if isinstance(entry, dict) else entry
                if not isinstance(value, str) or any(ord(c) < 32 for c in value):
                    raise DeckError(f'Invalid library path in {folders}')
                path = safe(Path(value))
                if path in listed:
                    raise DeckError(f'Duplicate library in {folders}: {path}')
                listed.add(path)
            libraries.update(listed)
    if safe(media).is_dir():
        for mount in media.iterdir():
            safe(mount)
            if mount.is_dir():
                libraries.update((mount, mount / 'SteamLibrary'))
    manifest_name = f'appmanifest_{profile.appid}.acf'
    manifests = [path for root in sorted(libraries)
                 if (path := safe(root / 'steamapps' / manifest_name)).exists()]
    if len(manifests) != 1:
        raise DeckError(f'Expected one app {profile.appid} manifest, found {len(manifests)}: {manifests}')
    apps = manifests[0].parent
    manifest = vdf(manifests[0]).get('appstate', {})
    name = manifest.get('installdir') if isinstance(manifest, dict) else None
    if (not isinstance(name, str) or not name.strip() or name in {'.', '..'}
            or any(c in name for c in '/\\:\x00') or any(ord(c) < 32 for c in name)
            or manifest.get('appid') != profile.appid):
        raise DeckError(f'Invalid app {profile.appid} manifest or installdir')
    game = safe(apps / 'common' / name)
    validate_executable(safe(backup_path(game, profile=profile)) if restoring else game, profile=profile)
    if not restoring:
        prefix = apps / 'compatdata' / profile.appid / 'pfx'
        if not safe(prefix / 'drive_c').is_dir() or not safe(prefix / 'system.reg').is_file():
            raise DeckError('Initialize the Proton prefix by launching the game through Steam first.')
    return game


def validate_executable(game, *, profile=DEFAULT_GAME):
    if not game.is_dir():
        raise DeckError(f'Game folder is missing: {game}')
    children = list(safe(game).iterdir())
    executable = profile.executable.casefold()
    executables = [path for path in children if path.name.casefold() == executable]
    if (len(executables) != 1 or not safe(executables[0]).is_file()
            or executables[0].stat().st_nlink != 1):
        raise DeckError(f'Expected exactly one {profile.executable} in {game}')
    other_executables = {other.executable.casefold() for other in PROFILES.values()} - {executable}
    if any(path.name.casefold() in other_executables for path in children):
        raise DeckError(f'Found an executable for another supported game in {game}')


def check_closed(proc=Path('/proc'), *, profile=DEFAULT_GAME):
    executable = profile.executable.lower().encode('ascii')
    for process in proc.iterdir():
        if not process.name.isdecimal():
            continue
        try:
            comm = (process / 'comm').read_bytes().strip().lower()
            if comm == executable:
                raise DeckError(f'Close {profile.title} before continuing.')
            args = (process / 'cmdline').read_bytes().lower().split(b'\0')
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            continue
        if any(arg.replace(b'\\', b'/').rsplit(b'/', 1)[-1] == executable
               for arg in args):
            raise DeckError(f'Close {profile.title} before continuing.')


class HTTPSRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urlsplit(newurl).scheme != 'https':
            raise DeckError('Refused a download redirect outside HTTPS.')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def open_download(profile):
    return build_opener(HTTPSRedirect()).open(profile.url, timeout=60)


def download(home, *, profile=DEFAULT_GAME):
    downloads = safe(home / 'Downloads')
    downloads.mkdir(exist_ok=True)
    private = Path(tempfile.mkdtemp(prefix='deck47-', dir=downloads))
    installer = private / profile.url.rsplit('/', 1)[-1]
    digest = hashlib.sha256()
    with open_download(profile) as response, os.fdopen(os.open(
            installer, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb') as output:
        for chunk in iter(lambda: response.read(1024 * 1024), b''):
            output.write(chunk)
            digest.update(chunk)
    if digest.hexdigest() != profile.sha256:
        raise DeckError(f'Installer SHA-256 mismatch. Unverified download retained at {installer}')
    return installer


def backup_path(game, *, profile=DEFAULT_GAME):
    suffix = '.deck47-original'
    if profile.appid != DEFAULT_GAME.appid:
        suffix += '-' + profile.appid
    return game.with_name(game.name + suffix)


@contextmanager
def locked(game):
    fd = os.open(safe(game.parent), os.O_RDONLY | os.O_DIRECTORY)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise DeckError('Another Deck47 operation is active in this Steam library.') from exc
        yield
    finally:
        os.close(fd)


def fingerprint(root):
    entries = {}

    def visit(path):
        info = path.lstat()
        mode = info.st_mode
        relative = str(path.relative_to(root)).casefold()
        if relative in entries:
            raise DeckError(f'Duplicate case-insensitive path: {path}')
        if stat.S_ISDIR(mode):
            entries[relative] = (path.name, mode)
            for child in path.iterdir():
                visit(child)
        elif stat.S_ISREG(mode) and info.st_nlink == 1:
            digest = hashlib.sha256()
            with path.open('rb') as file:
                for chunk in iter(lambda: file.read(1024 * 1024), b''):
                    digest.update(chunk)
            entries[relative] = (path.name, mode, info.st_size, digest.digest())
        else:
            raise DeckError(f'Symlink, hard link or special file refused: {path}')

    visit(safe(root))
    return entries


def mod_file(game, relative):
    path = game
    for component in relative.split('/'):
        matches = [child for child in path.iterdir()
                   if child.name.casefold() == component.casefold()]
        if len(matches) != 1:
            raise DeckError(f'Missing or ambiguous mod file: {game / relative}')
        path = safe(matches[0])
    info = path.stat()
    if not stat.S_ISREG(info.st_mode) or not info.st_size or info.st_nlink != 1:
        raise DeckError(f'Missing or invalid mod file: {path}')
    return path


def verify_mod(game, *, profile=DEFAULT_GAME):
    files = {relative: mod_file(safe(game), relative) for relative in profile.required_files}
    for relative, settings in ((profile.widescreen_ini, {b'Width': b'1280', b'Height': b'800'}),
                               ('dgVoodoo.conf', {b'FPSLimit': b'60'})):
        path = files[relative]
        data = path.read_bytes()
        for key, value in settings.items():
            data, count = re.subn(rb'(?im)^([ \t]*' + key +
                                  rb'[ \t]*=[ \t]*)[^\r\n;#]*',
                                  lambda match: match[1] + value, data)
            if count != 1:
                raise DeckError(f'Expected exactly one {key.decode()} setting in {path}')
        path.write_bytes(data)


def install(game, home, wizard, proc=Path('/proc'), *, profile=DEFAULT_GAME):
    with locked(game):
        check_closed(proc, profile=profile)
        backup = safe(backup_path(game, profile=profile))
        if backup.exists():
            raise DeckError(f'Original backup already exists: {backup}')
        validate_executable(game, profile=profile)
        original = fingerprint(game)
        if any(name.casefold() in original for name in profile.required_files):
            raise DeckError('Existing enhancement-pack files found. Install requires an original game.')
        installer = download(home, profile=profile)
        stage_dir = Path(tempfile.mkdtemp(prefix='.deck47-copy-', dir=game.parent))
        stage = stage_dir / game.name
        shutil.copytree(game, stage, symlinks=True)
        staged = fingerprint(stage)
        # The two roots share a basename, so the complete fingerprints are comparable.
        if original != staged or original != fingerprint(game):
            raise DeckError(f'Game changed or copy verification failed. Copy retained at {stage}')
        check_closed(proc, profile=profile)
        game.rename(backup)
        try:
            stage.rename(game)
            wizard(installer, game)
            check_closed(proc, profile=profile)
            validate_executable(safe(game), profile=profile)
            verify_mod(game, profile=profile)
        except BaseException as failure:
            try:
                validate_executable(backup, profile=profile)
                reactivate(game, backup)
            except (OSError, DeckError) as recovery:
                raise DeckError(f'{failure}. Automatic recovery failed: {recovery}. '
                                f'Original folder: {backup}. Run restore after resolving the error.') from failure
            raise


def reactivate(game, backup):
    retained = None
    safe(game.parent)
    # Rename the directory entry itself, even if the wizard replaced it with a symlink.
    if os.path.lexists(game):
        archive = Path(tempfile.mkdtemp(prefix='.deck47-retained-', dir=game.parent))
        retained = archive / game.name
        game.rename(retained)
    try:
        backup.rename(game)
    except OSError as exc:
        raise DeckError(f'Could not reactivate {backup}; retained working folder: {retained}') from exc
    print(f'Original reactivated at {game}')
    if retained is not None:
        print(f'Modded or partial files and any saves in that folder retained at {retained}')
    print('The Proton prefix and any saves stored there were left as they are.')


def restore(game, proc=Path('/proc'), *, profile=DEFAULT_GAME):
    with locked(game):
        check_closed(proc, profile=profile)
        backup = safe(backup_path(game, profile=profile))
        validate_executable(backup, profile=profile)
        fingerprint(backup)
        reactivate(game, backup)


def launcher(*, profile=DEFAULT_GAME):
    native = shutil.which('protontricks-launch')
    flatpak = shutil.which('flatpak') if not native else None
    flatpak_app = 'com.github.Matoking.protontricks'
    if not (native or flatpak):
        raise DeckError('Install Protontricks (native or Flatpak) before running install.')

    if flatpak:
        try:
            subprocess.run([flatpak, 'info', flatpak_app], check=True, capture_output=True)
        except subprocess.CalledProcessError as exc:
            raise DeckError('Install Protontricks for Flatpak before running install.') from exc

    def wizard(installer, game):
        if native:
            command = [native]
        else:
            apps = game.parent.parent
            command = [flatpak, 'run', '--command=protontricks-launch',
                       f'--filesystem={installer.parent}:ro', f'--filesystem={apps}:ro',
                       f'--filesystem={game}', f'--filesystem={apps / "compatdata" / profile.appid}',
                       flatpak_app]
        wine_path = 'Z:' + str(game).replace('/', '\\')
        print(f'Game folder: {game}\nWine destination: {wine_path}', flush=True)
        print('In the wizard, select that destination, keep the other defaults '
              '(Direct3D and x1), and untick launch MulderConfig before finishing.', flush=True)
        subprocess.run([*command, '--appid', profile.appid, str(installer)], check=True)

    return wizard


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    actions = ('check', 'install', 'restore')
    parser.add_argument('action', nargs='?', choices=actions)
    parser.add_argument('--game', choices=PROFILES, metavar='APPID',
                        help=f'Steam app ID (default for commands: {DEFAULT_GAME.appid})')
    args = parser.parse_args(argv)
    action = args.action
    try:
        appid = args.game
        if action is None:
            print('Deck47')
            if appid is None:
                for game_profile in PROFILES.values():
                    print(f'  {game_profile.appid:>6}  {game_profile.title}')
                while appid not in PROFILES:
                    appid = input(f'Choose a Steam app ID or quit [{DEFAULT_GAME.appid}]: ').strip()
                    appid = appid.lower() or DEFAULT_GAME.appid
                    if appid == 'quit':
                        return 0
            print('  check    Find the Steam game, check Proton and confirm the game is closed')
            print('  install  Verify the download and run the enhancement-pack wizard')
            print('  restore  Reactivate the original and retain the current game folder')
            while action not in actions:
                action = input('Choose check, install, restore or quit [check]: ').strip().lower() or 'check'
                if action == 'quit':
                    return 0

        profile = PROFILES[appid] if appid else DEFAULT_GAME
        home = Path.home()
        game = discover(home, Path('/run/media/deck'), restoring=action == 'restore', profile=profile)
        backup = safe(backup_path(game, profile=profile))
        if action == 'check':
            check_closed(profile=profile)
            print(f'Found {profile.title} at {game}. Proton is initialized and the game is closed.')
            if backup.exists():
                print(f'Original backup: {backup}')
        elif action == 'install':
            wizard = launcher(profile=profile)
            if profile.warning:
                print(f'Warning: {profile.warning}', file=sys.stderr, flush=True)
            install(game, home, wizard, profile=profile)
            print(f'Enhancement pack verified at {game}. Resolution 1280×800, FPS limit 60.')
            restore_game = f' --game {profile.appid}' if profile != DEFAULT_GAME else ''
            print(f'Original retained at {backup}. Run restore{restore_game} to reactivate it.')
        else:
            restore(game, profile=profile)
        return 0
    except (DeckError, OSError, ValueError, subprocess.CalledProcessError) as exc:
        print(f'Deck47: {exc}', file=sys.stderr)
        return 1
    except (KeyboardInterrupt, EOFError):
        print('Deck47 cancelled.', file=sys.stderr)
        return 130


if __name__ == '__main__':
    sys.exit(main())
