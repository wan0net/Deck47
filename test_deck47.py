from dataclasses import replace
import hashlib
import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import deck47


class Deck47Tests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.home = self.root / 'home'
        self.internal = self.home / '.local/share/Steam'
        self.media = self.root / 'media'
        self.proc = self.root / 'proc'
        self.proc.mkdir()
        self.game = self.make_game(self.internal)

    def make_game(self, library, name='Hitman Codename 47'):
        apps = library / 'steamapps'
        game = apps / 'common' / name
        game.mkdir(parents=True)
        (game / 'hITMAN.eXE').write_bytes(b'original')
        (apps / 'appmanifest_6900.acf').write_text(
            f'"AppState" {{ "appid" "6900" "installdir" "{name}" }}')
        prefix = apps / 'compatdata/6900/pfx'
        (prefix / 'drive_c').mkdir(parents=True)
        (prefix / 'system.reg').touch()
        return game

    def discover(self):
        return deck47.discover(self.home, self.media)

    def test_internal_game_uses_manifest_and_case_insensitive_exe(self):
        self.assertEqual(self.discover(), self.game)

    def test_sd_game_found_through_libraryfolders_and_mount(self):
        external = self.media / 'card' / 'SteamLibrary'
        game = self.make_game(external, 'H47')
        (self.internal / 'steamapps/appmanifest_6900.acf').unlink()
        (self.internal / 'steamapps/libraryfolders.vdf').write_text(
            f'"libraryfolders" {{ "0" {{ "path" "{self.internal}" }} '
            f'"1" {{ "path" "{external}" "apps" {{ "6900" "10" }} }} }}')
        self.assertEqual(self.discover(), game)
        (self.internal / 'steamapps/libraryfolders.vdf').unlink()
        self.assertEqual(self.discover(), game)

    def test_duplicate_installations_are_refused(self):
        self.make_game(self.media / 'card')
        with self.assertRaisesRegex(deck47.DeckError, 'found 2'):
            self.discover()

    def test_manifest_traversal_is_refused(self):
        (self.internal / 'steamapps/appmanifest_6900.acf').write_text(
            '"AppState" { "installdir" "../outside" }')
        with self.assertRaisesRegex(deck47.DeckError, 'installdir'):
            self.discover()

    def test_symlinked_executable_is_refused(self):
        exe = self.game / 'hITMAN.eXE'
        exe.rename(self.root / 'exe')
        exe.symlink_to(self.root / 'exe')
        with self.assertRaisesRegex(deck47.DeckError, 'Symlink'):
            self.discover()

    def test_uninitialized_prefix_is_refused(self):
        (self.internal / 'steamapps/compatdata/6900/pfx/system.reg').unlink()
        with self.assertRaisesRegex(deck47.DeckError, 'Initialize'):
            self.discover()

    def test_running_game_is_refused(self):
        process = self.proc / '123'
        process.mkdir()
        (process / 'comm').write_text('wine-preloader\n')
        (process / 'cmdline').write_bytes(b'Z:\\games\\Hitman.Exe\0')
        with self.assertRaisesRegex(deck47.DeckError, 'Close Hitman'):
            deck47.check_closed(self.proc)

    def test_download_mismatch_never_reaches_wizard(self):
        with patch('deck47.open_download', return_value=io.BytesIO(b'wrong')):
            with self.assertRaisesRegex(deck47.DeckError, 'SHA-256'):
                deck47.download(self.home)
        files = list((self.home / 'Downloads').glob('*/*'))
        self.assertEqual(len(files), 1)
        self.assertEqual(files[0].parent.stat().st_mode & 0o777, 0o700)
        self.assertEqual(files[0].stat().st_mode & 0o777, 0o600)

    def test_install_keeps_original_and_configures_verified_mod(self):
        inode = self.game.stat().st_ino
        (self.game / 'Save').mkdir()

        def wizard(installer, game):
            self.assertEqual(installer.read_bytes(), b'verified fixture')
            self.assertEqual(game, self.game)
            self.assertTrue((game / 'Save').is_dir())
            self.assertNotEqual(game.stat().st_ino, inode)
            self.assertEqual(deck47.backup_path(game).stat().st_ino, inode)
            self.write_mod(game)

        profile = replace(deck47.DEFAULT_GAME,
                          sha256=hashlib.sha256(b'verified fixture').hexdigest())
        with patch('deck47.open_download', return_value=io.BytesIO(b'verified fixture')):
            deck47.install(self.game, self.home, wizard, self.proc, profile=profile)
        self.assertEqual((self.game / self.fix_ini).read_bytes(),
                         b'[MAIN]\r\nWidth = 1280\r\nHeight=800\r\n')
        self.assertEqual((self.game / 'dgVoodoo.conf').read_text(), 'FPSLimit = 60\n')
        self.assertFalse((deck47.backup_path(self.game) / 'dsound.dll').exists())

    fix_ini = 'scripts/HitmanCodename47WidescreenFix.ini'

    def write_mod(self, game):
        (game / 'scripts').mkdir()
        for name in ('dsound.dll', 'DDraw.dll', 'D3DImm.dll',
                     'scripts/HitmanCodename47WidescreenFix.asi'):
            (game / name).write_bytes(b'fixture')
        (game / self.fix_ini).write_bytes(b'[MAIN]\r\nWidth = 0\r\nHeight=0\r\n')
        (game / 'dgVoodoo.conf').write_text('FPSLimit = 0\n')

    def test_failed_wizard_on_sd_reactivates_original_and_keeps_partial_saves(self):
        game = self.make_game(self.media / 'card')
        inode = game.stat().st_ino

        def wizard(installer, folder):
            (folder / 'Save').mkdir()
            (folder / 'Save/new.sav').write_text('keep')
            raise deck47.DeckError('wizard failed')

        with patch('deck47.download', return_value=self.root / 'fixture.exe'):
            with self.assertRaisesRegex(deck47.DeckError, 'wizard failed'):
                deck47.install(game, self.home, wizard, self.proc)
        self.assertEqual(game.stat().st_ino, inode)
        self.assertFalse(deck47.backup_path(game).exists())
        archives = list(game.parent.glob('.deck47-retained-*/' + game.name))
        self.assertEqual(len(archives), 1)
        self.assertEqual((archives[0] / 'Save/new.sav').read_text(), 'keep')

    def test_restore_recovers_when_active_folder_is_missing(self):
        backup = self.game.with_name(self.game.name + '.deck47-original')
        self.game.rename(backup)
        game = deck47.discover(self.home, self.media, restoring=True)
        deck47.restore(game, self.proc)
        self.assertTrue((game / 'hITMAN.eXE').exists())
        self.assertFalse(backup.exists())

    def test_flatpak_launch_uses_narrow_paths_and_reports_wine_destination(self):
        installer = self.home / 'Downloads/deck47-test/pack.exe'
        output = io.StringIO()
        with patch('deck47.shutil.which', side_effect=lambda name: (
                '/usr/bin/flatpak' if name == 'flatpak' else None)), \
                patch('deck47.subprocess.run') as run, patch('sys.stdout', output):
            deck47.launcher()(installer, self.game)
        command = run.call_args.args[0]
        self.assertEqual(command[:3], ['/usr/bin/flatpak', 'run', '--command=protontricks-launch'])
        self.assertIn(f'--filesystem={installer.parent}:ro', command)
        self.assertIn(f'--filesystem={self.game}', command)
        self.assertNotIn('--filesystem=host', command)
        self.assertEqual(command[-3:], ['--appid', '6900', str(installer)])
        self.assertIn('Z:' + str(self.game).replace('/', '\\'), output.getvalue())
        self.assertIn('MulderConfig', output.getvalue())

    def test_cli_defaults_to_menu_and_check(self):
        output = io.StringIO()
        with patch('deck47.Path.home', return_value=self.home), \
                patch('deck47.check_closed') as closed, \
                patch('builtins.input', side_effect=['', 'check']) as prompt, \
                patch('sys.stdout', output):
            self.assertEqual(deck47.main([]), 0)
            self.assertEqual(deck47.main(['check']), 0)
        self.assertEqual(closed.call_count, 2)
        self.assertIn('check', prompt.call_args.args[0])
        self.assertIn(str(self.game), output.getvalue())

    def test_successful_wizard_exit_without_required_files_rolls_back(self):
        with patch('deck47.download', return_value=self.root / 'fixture.exe'):
            with self.assertRaisesRegex(deck47.DeckError, 'dsound.dll'):
                deck47.install(self.game, self.home, lambda *_: None, self.proc)
        self.assertFalse(deck47.backup_path(self.game).exists())
        self.assertEqual((self.game / 'hITMAN.eXE').read_bytes(), b'original')

    def test_restore_retains_modded_folder_and_saves(self):
        with patch('deck47.download', return_value=self.root / 'fixture.exe'):
            deck47.install(self.game, self.home, lambda _, game: self.write_mod(game), self.proc)
        (self.game / 'new.sav').write_bytes(b'modded save')
        deck47.restore(self.discover(), self.proc)
        archives = list(self.game.parent.glob('.deck47-retained-*/' + self.game.name))
        self.assertEqual((archives[0] / 'new.sav').read_bytes(), b'modded save')
        self.assertFalse((self.game / 'dsound.dll').exists())

    def test_install_refuses_existing_pack_before_download(self):
        (self.game / 'DSOUND.DLL').write_bytes(b'already modded')
        with patch('deck47.download') as download:
            with self.assertRaisesRegex(deck47.DeckError, 'Existing'):
                deck47.install(self.game, self.home, None, self.proc)
        download.assert_not_called()

    def test_install_refuses_existing_backup_before_download(self):
        deck47.backup_path(self.game).mkdir()
        with patch('deck47.download') as download:
            with self.assertRaisesRegex(deck47.DeckError, 'backup already exists'):
                deck47.install(self.game, self.home, None, self.proc)
        download.assert_not_called()

    def test_copy_mismatch_leaves_original_active(self):
        inode = self.game.stat().st_ino
        copytree = deck47.shutil.copytree

        def corrupt(source, destination, **kwargs):
            copytree(source, destination, **kwargs)
            (destination / 'hITMAN.eXE').write_bytes(b'corrupt')

        with patch('deck47.download', return_value=self.root / 'fixture.exe'), \
                patch('deck47.shutil.copytree', side_effect=corrupt):
            with self.assertRaisesRegex(deck47.DeckError, 'copy verification failed'):
                deck47.install(self.game, self.home, None, self.proc)
        self.assertEqual(self.game.stat().st_ino, inode)
        self.assertFalse(deck47.backup_path(self.game).exists())


    def test_wizard_removing_game_executable_rolls_back(self):
        def wizard(_, game):
            self.write_mod(game)
            (game / 'hITMAN.eXE').unlink()

        with patch('deck47.download', return_value=self.root / 'fixture.exe'):
            with self.assertRaisesRegex(deck47.DeckError, 'Hitman.exe'):
                deck47.install(self.game, self.home, wizard, self.proc)
        self.assertEqual((self.game / 'hITMAN.eXE').read_bytes(), b'original')

    def test_discovery_requires_explicit_matching_appid(self):
        manifest = self.internal / 'steamapps/appmanifest_6900.acf'
        for appid in ('', '"appid" "6850"'):
            with self.subTest(appid=appid):
                manifest.write_text(f'"AppState" {{ {appid} "installdir" "{self.game.name}" }}')
                with self.assertRaisesRegex(deck47.DeckError, 'Invalid app 6900'):
                    self.discover()

    def test_restore_discovery_does_not_need_a_prefix(self):
        self.game.rename(deck47.backup_path(self.game))
        (self.internal / 'steamapps/compatdata/6900/pfx/system.reg').unlink()
        self.assertEqual(deck47.discover(self.home, self.media, restoring=True), self.game)

    def make_profile_game(self, profile):
        apps = self.internal / 'steamapps'
        game = apps / 'common' / profile.appid
        game.mkdir()
        (game / profile.executable.swapcase()).write_bytes(b'original')
        (apps / f'appmanifest_{profile.appid}.acf').write_text(
            f'"AppState" {{ "appid" "{profile.appid}" "installdir" "{game.name}" }}')
        prefix = apps / 'compatdata' / profile.appid / 'pfx'
        (prefix / 'drive_c').mkdir(parents=True)
        (prefix / 'system.reg').touch()
        return game

    def test_discovery_and_process_checks_use_selected_profile(self):
        profile = deck47.PROFILES['247430']
        game = self.make_profile_game(profile)
        self.assertEqual(deck47.discover(self.home, self.media, profile=profile), game)
        process = self.proc / '123'
        process.mkdir()
        (process / 'comm').write_text('wine-preloader\n')
        (process / 'cmdline').write_bytes(b'Z:\\games\\HITMANCONTRACTS.EXE\0')
        deck47.check_closed(self.proc)
        with self.assertRaisesRegex(deck47.DeckError, 'Close Hitman: Contracts'):
            deck47.check_closed(self.proc, profile=profile)
        (game / profile.executable.swapcase()).rename(game / 'hitman.exe')
        with self.assertRaisesRegex(deck47.DeckError, 'HitmanContracts.exe'):
            deck47.discover(self.home, self.media, profile=profile)

    def test_each_profile_installs_rolls_back_and_restores_in_isolation(self):
        packs = {
            '6900': ('codename-47', ('dsound.dll', 'DDraw.dll', 'D3DImm.dll',
                                    'scripts/HitmanCodename47WidescreenFix.asi'), self.fix_ini),
            '6850': ('2-silent-assassin', ('d3d8.dll', 'd3d8Hooked.dll', 'scripts/h2w.asi'),
                     'scripts/h2.ini'),
            '247430': ('contracts', ('d3d8.dll', 'd3d8Hooked.dll', 'scripts/h3w.asi'),
                       'scripts/h3.ini'),
            '6860': ('blood-money', ('d3d9.dll', 'dxwrapper.dll', 'dxwrapper.ini',
                                    'd3d9_dgVoodoo2.dll', 'scripts/h4w.dll'), 'scripts/h4.ini'),
        }
        games = {appid: self.make_profile_game(profile)
                 for appid, profile in deck47.PROFILES.items() if appid != '6900'}
        games['6900'] = self.game
        for appid, (slug, files, ini) in packs.items():
            with self.subTest(appid=appid), patch('sys.stdout', io.StringIO()):
                game = games[appid]
                original = deck47.fingerprint(game)
                neighbors = {peer: deck47.fingerprint(path) for peer, path in games.items()
                             if peer != appid}
                profile = replace(deck47.PROFILES[appid],
                                  sha256=hashlib.sha256(appid.encode()).hexdigest())
                backup = deck47.backup_path(game, profile=profile)

                def wizard(installer, folder, *, valid):
                    self.assertEqual(folder, game)
                    self.assertEqual(installer.name, f'hitman-{slug}-enhancement-pack.exe')
                    self.assertEqual(installer.read_bytes(), appid.encode())
                    self.assertEqual({path: info for path, info in deck47.fingerprint(backup).items()
                                      if path != '.'},
                                     {path: info for path, info in original.items() if path != '.'})
                    for relative in files + (ini, 'dgVoodoo.conf'):
                        path = folder / relative.swapcase()
                        path.parent.mkdir(exist_ok=True)
                        path.write_bytes(b'fixture')
                    (folder / ini.swapcase()).write_bytes(b'Width\t= 0\r\nHeight=0\r\n')
                    (folder / 'DGvOODOO.CONF').write_bytes(b'FPSLimit = 0\n')
                    (folder / 'new.sav').touch()
                    if not valid:
                        (folder / ini.swapcase()).unlink()

                for valid in (False, True):
                    with patch('deck47.open_download', return_value=io.BytesIO(appid.encode())) as fetch:
                        if valid:
                            deck47.install(game, self.home, lambda i, g: wizard(i, g, valid=True),
                                           self.proc, profile=profile)
                        else:
                            with self.assertRaisesRegex(deck47.DeckError, 'mod file'):
                                deck47.install(game, self.home, lambda i, g: wizard(i, g, valid=False),
                                               self.proc, profile=profile)
                            self.assertEqual(deck47.fingerprint(game), original)
                            self.assertFalse(backup.exists())
                        fetch.assert_called_once_with(profile)

                self.assertEqual((game / ini.swapcase()).read_bytes(), b'Width\t= 1280\r\nHeight=800\r\n')
                self.assertEqual((game / 'DGvOODOO.CONF').read_bytes(), b'FPSLimit = 60\n')
                apps = self.internal / 'steamapps'
                (apps / 'compatdata' / appid / 'pfx' / 'system.reg').unlink()
                self.assertEqual(deck47.discover(self.home, self.media, restoring=True, profile=profile),
                                 game)
                deck47.restore(game, self.proc, profile=profile)
                self.assertEqual(deck47.fingerprint(game), original)
                self.assertFalse(backup.exists())
                self.assertEqual(len(list(game.parent.glob(f'.deck47-retained-*/{game.name}/new.sav'))), 2)
                for peer, fingerprint in neighbors.items():
                    self.assertEqual(deck47.fingerprint(games[peer]), fingerprint)

    def test_duplicate_ini_keys_roll_back(self):
        def wizard(_, game):
            self.write_mod(game)
            # INI keys also have to be unambiguous on case-insensitive filesystems.
            (game / self.fix_ini).write_bytes(b'Width=0\nWIDTH=1\nHeight=0\n')

        with patch('deck47.download', return_value=self.root / 'fixture.exe'):
            with self.assertRaisesRegex(deck47.DeckError, 'exactly one Width'):
                deck47.install(self.game, self.home, wizard, self.proc)
        self.assertFalse(deck47.backup_path(self.game).exists())

    def test_flatpak_preflight_rejects_missing_protontricks(self):
        with patch('deck47.shutil.which', side_effect=lambda name: (
                '/usr/bin/flatpak' if name == 'flatpak' else None)), \
                patch('deck47.subprocess.run', side_effect=deck47.subprocess.CalledProcessError(
                    1, 'flatpak info')) as run:
            with self.assertRaisesRegex(deck47.DeckError, 'Install Protontricks'):
                deck47.launcher()
        self.assertEqual(run.call_args.args[0],
                         ['/usr/bin/flatpak', 'info', 'com.github.Matoking.protontricks'])

    def test_launcher_uses_selected_appid_and_prefix(self):
        profile = deck47.PROFILES['6850']
        app = 'com.github.Matoking.protontricks'
        installer = self.root / 'Downloads/pack.exe'
        with patch('deck47.shutil.which', side_effect=lambda name: (
                '/usr/bin/flatpak' if name == 'flatpak' else None)), \
                patch('deck47.subprocess.run') as run, patch('sys.stdout', io.StringIO()):
            deck47.launcher(profile=profile)(installer, self.game)
        preflight, launch = [call.args[0] for call in run.call_args_list]
        self.assertEqual(preflight, ['/usr/bin/flatpak', 'info', app])
        self.assertIn(f'--filesystem={self.internal / "steamapps/compatdata/6850"}', launch)
        self.assertEqual(launch[-4:], [app, '--appid', '6850', str(installer)])

    def test_cli_game_option_and_interactive_selection(self):
        profile = deck47.PROFILES['6860']
        game = self.make_profile_game(profile)
        output = io.StringIO()
        with patch('deck47.Path.home', return_value=self.home), \
                patch('deck47.check_closed') as closed, patch('sys.stdout', output), \
                patch('builtins.input', side_effect=['unknown', '6860', 'check']):
            self.assertEqual(deck47.main([]), 0)
            self.assertEqual(deck47.main(['check', '--game', '6860']), 0)
            self.assertEqual(deck47.main(['--game', '6860', 'check']), 0)
        self.assertEqual([call.kwargs['profile'] for call in closed.call_args_list], [profile] * 3)
        for selected in deck47.PROFILES.values():
            self.assertIn(selected.title, output.getvalue())
        self.assertIn(str(game), output.getvalue())

    def test_cli_passes_selected_profile_to_launcher_and_install_and_warns(self):
        profile = deck47.PROFILES['6850']
        game = self.make_profile_game(profile)
        output = io.StringIO()
        with patch('deck47.Path.home', return_value=self.home), patch('sys.stderr', output), \
                patch('deck47.launcher') as launcher, patch('deck47.install') as install:
            self.assertEqual(deck47.main(['install', '--game', '6850']), 0)
        launcher.assert_called_once_with(profile=profile)
        install.assert_called_once_with(game, self.home, launcher.return_value, profile=profile)
        self.assertIn('1.02 to 1.01', output.getvalue())

    def test_discovery_refuses_folder_containing_two_supported_games(self):
        (self.game / 'HitmanBloodMoney.exe').write_bytes(b'other game')
        with self.assertRaisesRegex(deck47.DeckError, 'another supported game'):
            self.discover()

    def test_rollback_reactivates_original_if_wizard_replaces_game_with_symlink(self):
        target = self.root / 'outside'
        target.mkdir()

        def wizard(_, folder):
            folder.rename(self.root / 'staged')
            folder.symlink_to(target, target_is_directory=True)

        with patch('deck47.download', return_value=self.root / 'fixture.exe'):
            with self.assertRaisesRegex(deck47.DeckError, 'Symlink refused'):
                deck47.install(self.game, self.home, wizard, self.proc)
        self.assertEqual((self.game / 'hITMAN.eXE').read_bytes(), b'original')
        self.assertFalse(deck47.backup_path(self.game).exists())
        self.assertEqual(list(target.iterdir()), [])
