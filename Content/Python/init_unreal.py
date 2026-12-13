"""Auto-runs on Unreal Engine 5.9 startup when launched via Canvas Face Studio."""
import os
import re
import sys
import unreal

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

PRESETS_ROOT = '/MetaHumanCharacter/Optional/Presets/'
CHARS_ROOT = '/Game/Characters/'
_state = {'handle': None, 'ticks': 0}


def _open_native_now():
    eal = unreal.EditorAssetLibrary
    mode = os.environ.get('MHFS_MODE', 'open').strip().lower()
    asset_path = os.environ.get('MHFS_ASSET', '').strip()
    if mode == 'new' or not asset_path:
        raw = os.environ.get('MHFS_NAME', 'Character01')
        name = re.sub(r'[^A-Za-z0-9_]+', '_', raw.strip()).strip('_') or 'Character01'
        preset = os.environ.get('MHFS_PRESET', 'Vivian').strip() or 'Vivian'
        folder = f'{CHARS_ROOT}{name}'
        asset_path = f'{folder}/MHC_{name}'
        if not eal.does_asset_exist(asset_path):
            src = PRESETS_ROOT + preset
            if not eal.does_asset_exist(src):
                src = PRESETS_ROOT + 'Vivian'
            eal.make_directory(folder)
            asset = eal.duplicate_asset(src, asset_path)
            if asset:
                eal.save_loaded_asset(asset, only_if_is_dirty=False)
    asset = unreal.load_asset(asset_path)
    if asset is not None:
        sub = unreal.get_editor_subsystem(unreal.AssetEditorSubsystem)
        sub.open_editor_for_assets([asset])
        unreal.log(f'Canvas Face Studio opened native editor for {asset_path}')


def _native_tick(_delta):
    _state['ticks'] += 1
    if _state['ticks'] < 15:
        return
    if _state['handle'] is not None:
        unreal.unregister_slate_post_tick_callback(_state['handle'])
        _state['handle'] = None
    try:
        _open_native_now()
    except Exception as exc:
        unreal.log_error(f'Canvas Face Studio native open error: {exc}')


launch_mode = os.environ.get('MHFS_LAUNCH', '').strip().lower()
if launch_mode == 'server':
    import face_studio_server
    face_studio_server.start()
elif launch_mode in ('1', 'native'):
    _state['handle'] = unreal.register_slate_post_tick_callback(_native_tick)
