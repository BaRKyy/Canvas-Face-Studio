"""Local HTTP bridge running inside hidden UE 5.9 for Canvas Face Studio.

Runs an HTTP server thread on 127.0.0.1 and marshals all Unreal Engine API calls
onto the main Slate tick so MetaHuman editing, dual-RT live SceneCapture2D
rendering, 3D scar/tattoo decals, emotes, Undo/Redo, Face Codes, and .zip
export/import happen cleanly with zero external Python dependencies.
"""
import base64
import collections
import copy
import hashlib
import hmac
import io
import json
import math
import os
import random
import re
import shutil
import stat
import struct
import subprocess
import tempfile
import threading
import time
import traceback
import urllib.parse
import zipfile
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import unreal

APP_VERSION = '4.0.0'
SESSION_TOKEN = os.environ.get('MHFS_TOKEN', '').strip()
MAX_UPLOAD_BYTES = 50 * 1024 * 1024
MAX_JSON_BYTES = 10 * 1024 * 1024
MAX_UNCOMPRESSED_BYTES = 150 * 1024 * 1024
MAX_FACE_CODE_DECOMPRESSED_BYTES = 2 * 1024 * 1024
ALLOWED_IMPORT_EXTS = {'.uasset', '.json', '.png', '.jpg', '.jpeg', '.txt'}
PRESETS_ROOT = '/MetaHumanCharacter/Optional/Presets/'
GROOMS_ROOT = '/MetaHumanCharacter/Optional/Grooms/Bindings/'
CHARS_ROOT = '/Game/Characters/'
DEFAULT_GARMENT_PATH = '/MetaHumanCharacter/Optional/Clothing/WI_DefaultGarment'
OVERLAY_DECAL_MAT_PATH = '/Game/Materials/M_FaceOverlayDecal'
ANIM_ROOT = '/MetaHumanCharacter/Optional/Animation/TemplateAnimations/'
FACE_PP_ANIM_BP_PATH = '/MetaHumanCharacter/Face/ABP_Face_PostProcess.ABP_Face_PostProcess_C'
BODY_NOOP_HIDE_TEX_PATH = '/MetaHumanCharacter/Lookdev_UHM/Common/Textures/Placeholders/T_Flat_White_C'

GROOM_FOLDERS = {
    'Hair': 'Hair',
    'Eyebrows': 'Eyebrows',
    'Eyelashes': 'Eyelashes',
    'Beard': 'Beards',
    'Mustache': 'Mustaches',
}

PRESET_META = [
    ('Vivian', 'female'), ('Ada', 'female'), ('Aera', 'female'),
    ('Asha', 'female'), ('Celeste', 'female'), ('Etta', 'female'), ('Grace', 'female'),
    ('Jelena', 'female'), ('Lani', 'female'), ('Sook-ja', 'female'), ('Sunita', 'female'),
    ('Tuya', 'female'), ('Zuri', 'female'),
    ('Dominic', 'male'), ('Aoi', 'male'), ('Bo', 'male'), ('Bruce', 'male'), ('Cameron', 'male'),
    ('Isaiah', 'male'), ('Jorge', 'male'), ('Kelvin', 'male'), ('Lorenzo', 'male'),
    ('Mateo', 'male'), ('Mikel', 'male'), ('Omari', 'male'), ('Orlando', 'male'),
    ('Trey', 'male'), ('Victor', 'male'), ('Walter', 'male'),
]
PRESET_GENDER = {n: g for n, g in PRESET_META}

QUALITY_PROFILES = {
    'ultra_light': {
        'hair_strands': 1,
        'use_hair_cards': False,
        'hair_msaa': 1,
        'draft_size': (288, 360),
        'hq_size': (576, 720),
        'pool_size': 384,
        'shadow_q': 1,
        'forced_lod_draft': 3,
        'forced_lod_hq': 2,
    },
    'balanced': {
        'hair_strands': 1,
        'use_hair_cards': False,
        'hair_msaa': 1,
        'draft_size': (320, 400),
        'hq_size': (640, 800),
        'pool_size': 512,
        'shadow_q': 2,
        'forced_lod_draft': 2,
        'forced_lod_hq': 1,
    },
    'high': {
        'hair_strands': 1,
        'use_hair_cards': False,
        'hair_msaa': 1,
        'draft_size': (384, 480),
        'hq_size': (768, 960),
        'pool_size': 1024,
        'shadow_q': 3,
        'forced_lod_draft': 1,
        'forced_lod_hq': 0,
    },
    'cinematic': {
        'hair_strands': 1,
        'use_hair_cards': False,
        'hair_msaa': 1,
        'draft_size': (448, 560),
        'hq_size': (960, 1200),
        'pool_size': 1536,
        'shadow_q': 3,
        'forced_lod_draft': 1,
        'forced_lod_hq': 0,
    },
}

GRAPHICS_PRESETS = {
    'ultra_light': {
        'lumen_gi': False,
        'lumen_reflections': False,
        'ray_tracing': False,
        'virtual_shadows': False,
        'hair_strands': False,
        'ambient_occlusion': False,
        'bloom': True,
        'anti_aliasing': True,
        'render_scale': 'standard',
    },
    'balanced': {
        'lumen_gi': False,
        'lumen_reflections': False,
        'ray_tracing': False,
        'virtual_shadows': False,
        'hair_strands': True,
        'ambient_occlusion': False,
        'bloom': True,
        'anti_aliasing': True,
        'render_scale': 'standard',
    },
    'high': {
        'lumen_gi': False,
        'lumen_reflections': False,
        'ray_tracing': False,
        'virtual_shadows': True,
        'hair_strands': True,
        'ambient_occlusion': True,
        'bloom': True,
        'anti_aliasing': True,
        'render_scale': 'sharp',
    },
    'cinematic': {
        'lumen_gi': True,
        'lumen_reflections': True,
        'ray_tracing': False,
        'virtual_shadows': True,
        'hair_strands': True,
        'ambient_occlusion': True,
        'bloom': True,
        'anti_aliasing': True,
        'render_scale': 'ultra',
    },
}

PHOTO_HALF_SPHERE_PATH = '/MetaHumanCharacter/LightingEnvironments/Dependencies/SM_HalfSphereBackground'
PHOTO_BG_PLANE_MAT_PATH = '/MetaHumanCharacter/LightingEnvironments/Dependencies/M_BackgoundPlane'
PHOTO_BG_GLOW_MAT_PATH = '/MetaHumanCharacter/LightingEnvironments/Dependencies/M_BackGlow'
PHOTO_BASIC_MAT_PATH = '/Engine/BasicShapes/BasicShapeMaterial'

PHOTO_BACKDROPS = {
    'dark_studio': {
        'id': 'dark_studio', 'label': 'Dark Studio',
        'base_color': '#181a20', 'floor_color': '#14161b', 'glow_color': '#566480',
        'glow': 0.28, 'floor_gloss': 0.25, 'unlit': False,
    },
    'white_studio': {
        'id': 'white_studio', 'label': 'Bright White Studio',
        'base_color': '#eceef2', 'floor_color': '#e4e7ec', 'glow_color': '#ffffff',
        'glow': 0.85, 'floor_gloss': 0.15, 'unlit': False,
    },
    'warm_cream': {
        'id': 'warm_cream', 'label': 'Warm Portrait Studio',
        'base_color': '#dcd0be', 'floor_color': '#cfc2ae', 'glow_color': '#fff0d8',
        'glow': 0.45, 'floor_gloss': 0.12, 'unlit': False,
    },
    'neon_cyber': {
        'id': 'neon_cyber', 'label': 'Neon Night Studio',
        'base_color': '#0b0e1c', 'floor_color': '#090b16', 'glow_color': '#18385c',
        'glow': 0.85, 'floor_gloss': 0.72, 'unlit': False,
    },
    'golden_sunset': {
        'id': 'golden_sunset', 'label': 'Golden Hour Glow',
        'base_color': '#2b1c18', 'floor_color': '#221512', 'glow_color': '#ff8e47',
        'glow': 1.35, 'floor_gloss': 0.30, 'unlit': False,
    },
    'midnight': {
        'id': 'midnight', 'label': 'Midnight Blue',
        'base_color': '#101830', 'floor_color': '#0b1224', 'glow_color': '#3560b0',
        'glow': 0.48, 'floor_gloss': 0.35, 'unlit': False,
    },
    'pastel_rose': {
        'id': 'pastel_rose', 'label': 'Soft Rose Studio',
        'base_color': '#d8bcc8', 'floor_color': '#ccb0bd', 'glow_color': '#ffd6e6',
        'glow': 0.55, 'floor_gloss': 0.18, 'unlit': False,
    },
    'green_screen': {
        'id': 'green_screen', 'label': 'Green Screen',
        'base_color': '#00b140', 'floor_color': '#00b140', 'glow_color': '#00b140',
        'glow': 1.0, 'floor_gloss': 0.0, 'unlit': True,
    },
    'transparent': {
        'id': 'transparent', 'label': 'Transparent PNG',
        'base_color': '#00b140', 'floor_color': '#00b140', 'glow_color': '#00b140',
        'glow': 1.0, 'floor_gloss': 0.0, 'unlit': True, 'transparent': True,
    },
    'custom': {
        'id': 'custom', 'label': 'Custom Color',
        'base_color': '#262b38', 'floor_color': '#1f232e', 'glow_color': '#526890',
        'glow': 0.35, 'floor_gloss': 0.25, 'unlit': False,
    },
}

PHOTO_BACKDROPS_META = [
    {
        'id': k, 'label': v['label'], 'base_color': v['base_color'],
        'glow_color': v['glow_color'], 'transparent': bool(v.get('transparent', False)),
    }
    for k, v in PHOTO_BACKDROPS.items()
]

OUTFIT_STYLE_PRESETS = [
    {'id': 'charcoal', 'label': 'Charcoal', 'color': '#262a33', 'roughness': 0.80},
    {'id': 'white', 'label': 'White', 'color': '#e8eaee', 'roughness': 0.82},
    {'id': 'black', 'label': 'Black', 'color': '#15171c', 'roughness': 0.78},
    {'id': 'navy', 'label': 'Navy', 'color': '#1e2d48', 'roughness': 0.80},
    {'id': 'crimson', 'label': 'Crimson', 'color': '#6e1e2a', 'roughness': 0.78},
    {'id': 'olive', 'label': 'Olive', 'color': '#34422c', 'roughness': 0.82},
    {'id': 'sand', 'label': 'Sand', 'color': '#c8ba9f', 'roughness': 0.84},
    {'id': 'plum', 'label': 'Plum', 'color': '#452847', 'roughness': 0.78},
]
OUTFIT_STYLE_MAP = {p['id']: p for p in OUTFIT_STYLE_PRESETS}
OUTFIT_STYLE_ALIASES = {'forest': 'olive', 'cream': 'sand'}
DEFAULT_OUTFIT_STYLE = {'preset': 'charcoal', 'color': '#262a33', 'roughness': 0.80}

ARCHETYPE_RECIPES = {
    'high_elf': {
        'label': 'High Elf',
        'desc': 'Long pointed ears, sculpted cheekbones & luminous golden eyes',
        'sculpt': [
            ('ears', 'helix_point', 2.8), ('ears', 'helix_height', 1.4), ('ears', 'ear_tilt', 0.9),
            ('eyes', 'outer_tilt', 0.75), ('eyes', 'size', 0.5),
            ('cheeks', 'upper_width', 0.6), ('jaw', 'lower_taper', -0.6),
        ],
        'skin': {'u': 0.16, 'v': 0.22, 'roughness': 0.95},
        'fantasy_tint': {'enabled': False, 'color': '#ffffff', 'intensity': 0.65},
        'eyes': {
            'iris': {
                'global_saturation': 2.2, 'global_tint': '#f0d478',
                'limbal_ring_size': 0.70, 'limbal_ring_color': '#261e0c',
            },
            'sclera': {'use_custom_tint': False, 'tint': '#ffffff', 'vascularity_intensity': 0.08},
        },
        'teeth': {'polycanine': 0.0, 'worn_down': 0.0},
    },
    'dark_elf': {
        'label': 'Dark Elf',
        'desc': 'Drow-inspired pointed ears, obsidian-violet skin & glowing eyes',
        'sculpt': [
            ('ears', 'helix_point', 3.0), ('ears', 'helix_height', 1.5), ('ears', 'ear_tilt', 1.0),
            ('eyes', 'outer_tilt', 0.9), ('cheeks', 'upper_width', 0.7), ('jaw', 'lower_taper', -0.7),
        ],
        'skin': {'u': 0.35, 'v': 0.45, 'roughness': 0.98},
        'fantasy_tint': {'enabled': True, 'color': '#4a3f66', 'intensity': 0.88},
        'eyes': {
            'iris': {
                'global_saturation': 3.2, 'global_tint': '#c86cff',
                'limbal_ring_size': 0.66, 'limbal_ring_color': '#1a0028',
            },
            'sclera': {'use_custom_tint': False, 'tint': '#ffffff', 'vascularity_intensity': 0.10},
        },
        'teeth': {'polycanine': 0.0, 'worn_down': 0.0},
        'makeup': {'eyes': {'type': 'SoftSmokey', 'primary_color': '#181020', 'opacity': 0.55}},
    },
    'vampire': {
        'label': 'Vampire',
        'desc': 'Pale porcelain skin, crimson gaze, sharp cheekbones & fangs',
        'sculpt': [
            ('ears', 'helix_point', 0.9), ('cheeks', 'lower_fullness', -0.9),
            ('cheeks', 'upper_width', 0.65), ('eyes', 'socket_depth', -0.45),
        ],
        'skin': {'u': 0.05, 'v': 0.12, 'roughness': 0.92},
        'fantasy_tint': {'enabled': True, 'color': '#dce2ee', 'intensity': 0.35},
        'eyes': {
            'iris': {
                'global_saturation': 3.4, 'global_tint': '#dc2626',
                'limbal_ring_size': 0.64, 'limbal_ring_color': '#180000',
            },
            'sclera': {'use_custom_tint': False, 'tint': '#ffffff', 'vascularity_intensity': 0.22},
        },
        'teeth': {'polycanine': 1.0, 'tooth_length': 0.25, 'worn_down': 0.0},
        'makeup': {'lips': {'type': 'Natural', 'color': '#5c1424', 'opacity': 0.42, 'roughness': 0.45}},
    },
    'orc': {
        'label': 'Orc',
        'desc': 'Heavy brow, broad jaw, pointed ears, olive skin & fangs',
        'sculpt': [
            ('ears', 'helix_point', 2.0), ('ears', 'protrusion', 1.4), ('ears', 'size', 1.1),
            ('brows', 'ridge_depth', 1.8), ('brows', 'height', -0.8),
            ('nose', 'width', 1.5), ('nose', 'nostril_flare', 1.2),
            ('jaw', 'width', 1.8), ('jaw', 'angle_width', 1.6),
            ('chin', 'width', 1.2), ('chin', 'tip_depth', 0.9),
        ],
        'skin': {'u': 0.42, 'v': 0.48, 'roughness': 1.12},
        'fantasy_tint': {'enabled': True, 'color': '#4c7344', 'intensity': 0.90},
        'eyes': {
            'iris': {
                'global_saturation': 2.8, 'global_tint': '#e89624',
                'limbal_ring_size': 0.66, 'limbal_ring_color': '#1a0c00',
            },
            'sclera': {'use_custom_tint': False, 'tint': '#ffffff', 'vascularity_intensity': 0.35},
        },
        'teeth': {'polycanine': 1.0, 'variation': 0.65, 'worn_down': 0.35},
    },
    'demon': {
        'label': 'Demon',
        'desc': 'Crimson skin, pitch-black eyes with molten irises & sharp fangs',
        'sculpt': [
            ('ears', 'helix_point', 2.5), ('ears', 'ear_tilt', 1.4),
            ('brows', 'arch', 1.6), ('brows', 'outer_tail', 1.5),
            ('eyes', 'outer_tilt', 1.1), ('cheeks', 'upper_width', 0.9), ('jaw', 'angle_width', 0.8),
        ],
        'skin': {'u': 0.38, 'v': 0.55, 'roughness': 1.02},
        'fantasy_tint': {'enabled': True, 'color': '#9c242b', 'intensity': 0.92},
        'eyes': {
            'iris': {
                'global_saturation': 3.6, 'global_tint': '#ffb020',
                'limbal_ring_size': 0.64, 'limbal_ring_color': '#200000',
            },
            'pupil': {'dilation': 0.25},
            'sclera': {'use_custom_tint': True, 'tint': '#0d0b10', 'vascularity_intensity': 0.0},
        },
        'teeth': {'polycanine': 1.0, 'tooth_length': 0.2},
    },
    'cyber': {
        'label': 'Cyber',
        'desc': 'Cool metallic skin sheen, neon synthetic eyes & sleek contours',
        'sculpt': [
            ('cheeks', 'upper_width', 0.55), ('jaw', 'angle_width', 0.55), ('nose', 'bridge_width', -0.45),
        ],
        'skin': {'u': 0.22, 'v': 0.26, 'roughness': 0.82},
        'fantasy_tint': {'enabled': True, 'color': '#9cb4cc', 'intensity': 0.30},
        'eyes': {
            'iris': {
                'iris_pattern': 'Iris009', 'global_saturation': 3.6, 'global_tint': '#00e5ff',
                'limbal_ring_size': 0.62, 'limbal_ring_color': '#00384d',
            },
            'sclera': {'use_custom_tint': True, 'tint': '#d4e4f2', 'vascularity_intensity': 0.0},
        },
        'teeth': {'polycanine': 0.0, 'worn_down': 0.0},
        'makeup': {'eyes': {'type': 'ClassicBar', 'primary_color': '#182838', 'opacity': 0.65, 'metalness': 0.85}},
    },
    'undead': {
        'label': 'Undead',
        'desc': 'Sunken gaunt cheeks, ashen pallor, cloudy eyes & weathered teeth',
        'sculpt': [
            ('cheeks', 'lower_fullness', -1.6), ('eyes', 'socket_depth', -1.1),
            ('lips', 'fullness', -0.6), ('nose', 'width', -0.5),
        ],
        'skin': {'u': 0.14, 'v': 0.20, 'roughness': 1.18},
        'fantasy_tint': {'enabled': True, 'color': '#6b756d', 'intensity': 0.82},
        'eyes': {
            'iris': {
                'global_saturation': 0.15, 'global_tint': '#d8e0dc',
                'limbal_ring_size': 0.80, 'limbal_ring_color': '#404844',
            },
            'pupil': {'dilation': 0.12},
            'sclera': {
                'use_custom_tint': True, 'tint': '#9a968c',
                'vascularity_intensity': 0.90, 'vascularity_coverage': 0.85,
            },
        },
        'teeth': {'worn_down': 0.7, 'variation': 0.8, 'receding_gums': 0.65, 'plaque_amount': 0.55},
    },
    'alien': {
        'label': 'Alien',
        'desc': 'Large tilted eyes, narrow nose, cerulean skin & dark cosmos gaze',
        'sculpt': [
            ('eyes', 'size', 2.2), ('eyes', 'outer_tilt', 1.5), ('eyes', 'spacing', 1.0),
            ('nose', 'width', -1.3), ('nose', 'depth', -1.0),
            ('chin', 'tip_length', 1.1), ('jaw', 'lower_taper', -1.4),
            ('ears', 'helix_point', 1.8), ('ears', 'size', -0.7),
        ],
        'skin': {'u': 0.24, 'v': 0.30, 'roughness': 0.88},
        'fantasy_tint': {'enabled': True, 'color': '#589eb0', 'intensity': 0.88},
        'eyes': {
            'iris': {
                'global_saturation': 3.2, 'global_tint': '#48b8ff',
                'limbal_ring_size': 0.62, 'limbal_ring_color': '#050814',
            },
            'pupil': {'dilation': 0.90},
            'sclera': {'use_custom_tint': True, 'tint': '#090b12', 'vascularity_intensity': 0.0},
        },
        'teeth': {'polycanine': 0.0},
    },
    'elder': {
        'label': 'Elder',
        'desc': 'Weathered mature skin detail, softer features & distinguished age',
        'sculpt': [
            ('cheeks', 'lower_fullness', -0.5), ('ears', 'lobe_drop', 0.8),
            ('brows', 'height', -0.4), ('lips', 'fullness', -0.4),
        ],
        'skin': {'face_texture_index': 36, 'body_texture_index': 36, 'roughness': 1.15},
        'fantasy_tint': {'enabled': False, 'color': '#ffffff', 'intensity': 0.65},
        'eyes': {
            'iris': {'global_saturation': 0.78, 'limbal_ring_size': 0.80},
            'sclera': {'use_custom_tint': False, 'tint': '#ffffff', 'vascularity_intensity': 0.35},
        },
        'teeth': {'worn_down': 0.35, 'receding_gums': 0.35, 'polycanine': 0.0},
    },
}
ARCHETYPE_META = [
    {'id': k, 'label': v['label'], 'desc': v['desc']}
    for k, v in ARCHETYPE_RECIPES.items()
]

PHOTO_POSES = [
    {'id': 'relaxed', 'label': 'Relaxed Stand', 'asset': ANIM_ROOT + 'Technical_Loops/Idle/mhc_mh001_fmn_b_idle', 'default_time': 0.25},
    {'id': 'warm_portrait', 'label': 'Warm Head Tilt', 'asset': ANIM_ROOT + 'Expression_Loops/HappyA/mhc_mh002_fmn_b_facialloop_happy_f_s001', 'default_time': 0.50},
    {'id': 'confident', 'label': 'Confident', 'asset': ANIM_ROOT + 'Expression_Loops/HappyB/mhc_mh002_fmn_b_facialloop_happy_m_s001', 'default_time': 0.45},
    {'id': 'fierce', 'label': 'Intense / Fierce', 'asset': ANIM_ROOT + 'Expression_Loops/AngerA/mhc_mh002_fmn_b_facialloop_angry_f_s001', 'default_time': 0.45},
    {'id': 'bold', 'label': 'Bold / Defiant', 'asset': ANIM_ROOT + 'Expression_Loops/AngerB/mhc_mh002_fmn_b_facialloop_angry_m_s001', 'default_time': 0.40},
    {'id': 'thoughtful', 'label': 'Thoughtful / Sad', 'asset': ANIM_ROOT + 'Expression_Loops/SadA/mhc_mh002_fmn_b_facialloop_sad_f_s001', 'default_time': 0.50},
    {'id': 'alert', 'label': 'Surprised / Alert', 'asset': ANIM_ROOT + 'Expression_Loops/SurpriseA/mhc_mh002_fmn_b_facialloop_surprise_m_s001', 'default_time': 0.45},
    {'id': 'guarded', 'label': 'Shy / Guarded', 'asset': ANIM_ROOT + 'Expression_Loops/FearA/mhc_mh002_fmn_b_facialloop_fear_f_s001', 'default_time': 0.45},
    {'id': 'expressive', 'label': 'Open / Expressive', 'asset': ANIM_ROOT + 'Technical_Loops/BodyROM/mhc_body_rom_body', 'default_time': 0.22},
    {'id': 'dynamic', 'label': 'Action Motion', 'asset': ANIM_ROOT + 'Technical_Loops/BodyROM/mhc_body_rom_body', 'default_time': 0.52},
    {'id': 'dramatic', 'label': 'Dramatic Turn', 'asset': ANIM_ROOT + 'Technical_Loops/BodyROM/mhc_body_rom_body', 'default_time': 0.78},
]
PHOTO_POSE_MAP = {p['id']: p for p in PHOTO_POSES}
PHOTO_POSES_META = [{'id': p['id'], 'label': p['label'], 'default_time': p['default_time']} for p in PHOTO_POSES]

PHOTO_FILTERS = {
    'natural': {
        'label': 'Natural', 'exposure': 0.0, 'contrast': 1.0, 'saturation': 1.0,
        'temp': 6500.0, 'tint': 0.0, 'vignette': 0.14, 'bloom': 0.08, 'grain': 0.0, 'sharpen': 0.10,
        'gamma': (1.0, 1.0, 1.0), 'gain': (1.0, 1.0, 1.0),
    },
    'cinematic': {
        'label': 'Cinema Teal & Warm', 'exposure': -0.08, 'contrast': 1.14, 'saturation': 1.06,
        'temp': 6100.0, 'tint': -0.05, 'vignette': 0.36, 'bloom': 0.18, 'grain': 0.08, 'sharpen': 0.25,
        'gamma': (0.96, 1.00, 1.04), 'gain': (1.05, 1.00, 0.94),
    },
    'noir': {
        'label': 'Black & White Noir', 'exposure': -0.10, 'contrast': 1.32, 'saturation': 0.0,
        'temp': 6500.0, 'tint': 0.0, 'vignette': 0.48, 'bloom': 0.10, 'grain': 0.18, 'sharpen': 0.35,
        'gamma': (0.98, 0.98, 0.98), 'gain': (1.02, 1.02, 1.02),
    },
    'warm_film': {
        'label': 'Warm Vintage Film', 'exposure': 0.06, 'contrast': 1.06, 'saturation': 0.94,
        'temp': 7600.0, 'tint': 0.06, 'vignette': 0.32, 'bloom': 0.22, 'grain': 0.16, 'sharpen': 0.05,
        'gamma': (1.01, 1.00, 0.97), 'gain': (1.06, 1.01, 0.92),
    },
    'cool_editorial': {
        'label': 'Cool Magazine', 'exposure': 0.08, 'contrast': 1.10, 'saturation': 0.92,
        'temp': 5300.0, 'tint': -0.04, 'vignette': 0.22, 'bloom': 0.12, 'grain': 0.04, 'sharpen': 0.30,
        'gamma': (0.98, 1.00, 1.03), 'gain': (0.95, 1.00, 1.06),
    },
    'sepia': {
        'label': 'Classic Sepia', 'exposure': 0.02, 'contrast': 1.10, 'saturation': 0.22,
        'temp': 8200.0, 'tint': 0.12, 'vignette': 0.42, 'bloom': 0.14, 'grain': 0.14, 'sharpen': 0.05,
        'gamma': (1.03, 0.99, 0.90), 'gain': (1.12, 1.00, 0.82),
    },
    'cyber_neon': {
        'label': 'Neon Pop', 'exposure': 0.05, 'contrast': 1.20, 'saturation': 1.35,
        'temp': 5600.0, 'tint': 0.14, 'vignette': 0.34, 'bloom': 0.45, 'grain': 0.06, 'sharpen': 0.35,
        'gamma': (1.00, 0.97, 1.05), 'gain': (1.04, 0.96, 1.10),
    },
    'dreamy': {
        'label': 'Soft Dreamy Glow', 'exposure': 0.16, 'contrast': 0.92, 'saturation': 0.96,
        'temp': 7000.0, 'tint': 0.08, 'vignette': 0.26, 'bloom': 0.62, 'grain': 0.05, 'sharpen': 0.0,
        'gamma': (1.03, 1.01, 1.02), 'gain': (1.04, 1.01, 1.02),
    },
    'vivid': {
        'label': 'Vibrant & Crisp', 'exposure': 0.10, 'contrast': 1.15, 'saturation': 1.26,
        'temp': 6650.0, 'tint': 0.0, 'vignette': 0.18, 'bloom': 0.12, 'grain': 0.0, 'sharpen': 0.45,
        'gamma': (1.0, 1.0, 1.0), 'gain': (1.03, 1.03, 1.03),
    },
}
PHOTO_FILTERS_META = [{'id': k, 'label': v['label']} for k, v in PHOTO_FILTERS.items()]

PHOTO_LIGHT_PRESETS = {
    'studio': {
        'label': 'Classic Studio', 'key_yaw': 38.0, 'key_pitch': 28.0, 'key_intensity': 9.5, 'key_warmth': 0.0,
        'key_color': '#ffffff', 'fill_intensity': 2.8, 'fill_color': '#ebf4ff', 'rim_intensity': 7.5,
        'rim_color': '#f5faff', 'sky_intensity': 0.14, 'key_size': 90.0, 'fill_size': 125.0, 'rim_size': 55.0,
    },
    'warm': {
        'label': 'Golden Warm', 'key_yaw': 36.0, 'key_pitch': 26.0, 'key_intensity': 10.5, 'key_warmth': 0.55,
        'key_color': '#ffe2be', 'fill_intensity': 3.2, 'fill_color': '#ffebd6', 'rim_intensity': 8.5,
        'rim_color': '#ffd296', 'sky_intensity': 0.16, 'key_size': 92.0, 'fill_size': 130.0, 'rim_size': 55.0,
    },
    'dramatic': {
        'label': 'Dramatic Shadows', 'key_yaw': 58.0, 'key_pitch': 22.0, 'key_intensity': 13.5, 'key_warmth': -0.15,
        'key_color': '#f5f7ff', 'fill_intensity': 0.7, 'fill_color': '#d8e4ff', 'rim_intensity': 12.5,
        'rim_color': '#ffffff', 'sky_intensity': 0.05, 'key_size': 52.0, 'fill_size': 95.0, 'rim_size': 45.0,
    },
    'neon': {
        'label': 'Neon Cyberpunk', 'key_yaw': 44.0, 'key_pitch': 20.0, 'key_intensity': 4.4, 'key_warmth': 0.0,
        'key_color': '#42d8ff', 'fill_intensity': 2.2, 'fill_color': '#ff4cc4', 'rim_intensity': 5.6,
        'rim_color': '#9b5eff', 'sky_intensity': 0.08, 'key_size': 92.0, 'fill_size': 125.0, 'rim_size': 65.0,
    },
    'soft_beauty': {
        'label': 'Soft Beauty', 'key_yaw': 10.0, 'key_pitch': 34.0, 'key_intensity': 7.8, 'key_warmth': 0.15,
        'key_color': '#fff6ec', 'fill_intensity': 4.4, 'fill_color': '#fff9f2', 'rim_intensity': 5.2,
        'rim_color': '#ffffff', 'sky_intensity': 0.20, 'key_size': 135.0, 'fill_size': 140.0, 'rim_size': 75.0,
    },
    'sunset': {
        'label': 'Sunset Backlit', 'key_yaw': 46.0, 'key_pitch': 12.0, 'key_intensity': 6.5, 'key_warmth': 0.75,
        'key_color': '#ffa864', 'fill_intensity': 2.0, 'fill_color': '#8c7ab8', 'rim_intensity': 9.0,
        'rim_color': '#ff7b36', 'sky_intensity': 0.10, 'key_size': 90.0, 'fill_size': 120.0, 'rim_size': 70.0,
    },
    'moonlight': {
        'label': 'Cool Moonlight', 'key_yaw': -44.0, 'key_pitch': 36.0, 'key_intensity': 9.8, 'key_warmth': -0.65,
        'key_color': '#9ec8ff', 'fill_intensity': 2.0, 'fill_color': '#446294', 'rim_intensity': 10.5,
        'rim_color': '#cfe4ff', 'sky_intensity': 0.08, 'key_size': 72.0, 'fill_size': 115.0, 'rim_size': 55.0,
    },
    'flat': {
        'label': 'Even Soft Light', 'key_yaw': 20.0, 'key_pitch': 16.0, 'key_intensity': 7.5, 'key_warmth': 0.0,
        'key_color': '#ffffff', 'fill_intensity': 6.5, 'fill_color': '#ffffff', 'rim_intensity': 5.5,
        'rim_color': '#ffffff', 'sky_intensity': 0.22, 'key_size': 140.0, 'fill_size': 140.0, 'rim_size': 80.0,
    },
}
PHOTO_LIGHTING_META = [{'id': k, 'label': v['label']} for k, v in PHOTO_LIGHT_PRESETS.items()]

PHOTO_RESOLUTIONS = {
    '1080p': {
        '16:9': (1920, 1080), '4:5': (1080, 1350), '1:1': (1080, 1080),
        '9:16': (1080, 1920), '21:9': (1920, 822),
    },
    '1440p': {
        '16:9': (2560, 1440), '4:5': (1440, 1800), '1:1': (1440, 1440),
        '9:16': (1440, 2560), '21:9': (2560, 1096),
    },
    '4k': {
        '16:9': (3840, 2160), '4:5': (1920, 2400), '1:1': (2160, 2160),
        '9:16': (2160, 3840), '21:9': (3840, 1644),
    },
}

PHOTO_ASPECT_RATIOS = {
    '16:9': 16.0 / 9.0,
    '4:5': 4.0 / 5.0,
    '1:1': 1.0,
    '9:16': 9.0 / 16.0,
    '21:9': 21.0 / 9.0,
}

LIGHT_PRESETS = {
    'studio': {
        'key_yaw': 38.0, 'key_pitch': 28.0, 'key_intensity': 9.5, 'key_warmth': 0.0,
        'fill_intensity': 2.8, 'rim_intensity': 7.5, 'sky_intensity': 0.14,
        'key_size': 90.0, 'fill_size': 125.0, 'rim_size': 55.0,
    },
    'warm': {
        'key_yaw': 39.0, 'key_pitch': 26.0, 'key_intensity': 10.0, 'key_warmth': 0.65,
        'fill_intensity': 3.0, 'rim_intensity': 8.0, 'sky_intensity': 0.16,
        'key_size': 90.0, 'fill_size': 130.0, 'rim_size': 55.0,
    },
    'dramatic': {
        'key_yaw': 52.0, 'key_pitch': 22.0, 'key_intensity': 12.5, 'key_warmth': -0.20,
        'fill_intensity': 1.0, 'rim_intensity': 11.0, 'sky_intensity': 0.06,
        'key_size': 55.0, 'fill_size': 100.0, 'rim_size': 45.0,
    },
    'flat': {
        'key_yaw': 20.0, 'key_pitch': 16.0, 'key_intensity': 7.5, 'key_warmth': 0.0,
        'fill_intensity': 6.5, 'rim_intensity': 5.5, 'sky_intensity': 0.22,
        'key_size': 140.0, 'fill_size': 140.0, 'rim_size': 80.0,
    },
}
LIGHT_PRESETS['soft'] = LIGHT_PRESETS['flat']

# Official UE 5.9 BodyConstraints groups (from SMetaHumanCharacterEditorBodyModelToolView.cpp)
BODY_GROUP_LIST = [
    ('Global', ['Masculine/Feminine', 'Muscularity', 'Fat', 'Height']),
    ('Upper Torso', [
        'Across Shoulder', 'Shoulder to Apex', 'Front Interscye Length',
        'Chest', 'Bust Span', 'Underbust', 'Neck to Waist',
    ]),
    ('Lower Torso', ['Waist', 'High Hip', 'Hip']),
    ('Neck', ['Neck', 'Neck Base', 'Neck Length']),
    ('Arms', [
        'Upper Arm Length', 'Lower Arm Length', 'Forearm', 'Bicep',
        'Elbow', 'Wrist', 'Hand Circumference',
    ]),
    ('Legs', ['Inseam', 'Thigh', 'Knee', 'Calf']),
    ('Diagnostics', ['Shoulder Height', 'Rise']),
]
BODY_GROUP_MAP = {name: grp for grp, names in BODY_GROUP_LIST for name in names}

BODY_PRESET_META = [
    {'id': 'fit', 'label': 'Fit / Everyday', 'desc': 'Natural, lean everyday proportions'},
    {'id': 'slim', 'label': 'Slim', 'desc': 'Slender, lean frame'},
    {'id': 'petite', 'label': 'Petite', 'desc': 'Shorter, compact build'},
    {'id': 'athletic', 'label': 'Athletic', 'desc': 'Toned, balanced muscle'},
    {'id': 'busty', 'label': 'Busty', 'desc': 'Full natural bust & lean waist'},
    {'id': 'hourglass', 'label': 'Hourglass', 'desc': 'Defined waist, balanced bust & hips'},
    {'id': 'curvy', 'label': 'Curvy', 'desc': 'Full hips & soft curves'},
    {'id': 'shredded', 'label': 'Shredded', 'desc': 'Lean, chiseled muscle & broad shoulders'},
    {'id': 'broad', 'label': 'Broad', 'desc': 'Wide shoulders, strong build'},
    {'id': 'soft', 'label': 'Soft', 'desc': 'Fuller, plush silhouette'},
    {'id': 'heavy', 'label': 'Heavy', 'desc': 'Full, heavier build across torso & limbs'},
    {'id': 'tall', 'label': 'Tall', 'desc': 'Long limbs & tall stature'},
]

# Calibrated normalized [0..1] constraint targets inside UE 5.9's safe [min, max]
BODY_PRESET_TARGETS = {
    'fit': {
        'Height': 0.56, 'Fat': 0.36, 'Muscularity': 0.42, 'Across Shoulder': 0.24,
        'Underbust': 0.11, 'Chest': 0.15, 'Bust Span': 0.22, 'Shoulder to Apex': 0.25,
        'Front Interscye Length': 0.19, 'Waist': 0.11, 'High Hip': 0.15, 'Hip': 0.23,
        'Thigh': 0.20, 'Calf': 0.22, 'Bicep': 0.14, 'Forearm': 0.16,
    },
    'slim': {
        'Height': 0.58, 'Fat': 0.26, 'Muscularity': 0.30, 'Across Shoulder': 0.18,
        'Underbust': 0.08, 'Chest': 0.09, 'Bust Span': 0.18, 'Shoulder to Apex': 0.24,
        'Front Interscye Length': 0.15, 'Waist': 0.07, 'High Hip': 0.10, 'Hip': 0.17,
        'Thigh': 0.13, 'Calf': 0.15, 'Bicep': 0.08, 'Forearm': 0.10,
    },
    'petite': {
        'Height': 0.16, 'Fat': 0.34, 'Muscularity': 0.32, 'Across Shoulder': 0.14,
        'Underbust': 0.09, 'Chest': 0.12, 'Bust Span': 0.18, 'Shoulder to Apex': 0.20,
        'Front Interscye Length': 0.14, 'Waist': 0.09, 'High Hip': 0.12, 'Hip': 0.18,
        'Thigh': 0.16, 'Calf': 0.16, 'Inseam': 0.18, 'Bicep': 0.10,
    },
    'athletic': {
        'Height': 0.62, 'Fat': 0.24, 'Muscularity': 0.66, 'Across Shoulder': 0.36,
        'Underbust': 0.18, 'Chest': 0.24, 'Bust Span': 0.24, 'Shoulder to Apex': 0.23,
        'Front Interscye Length': 0.28, 'Waist': 0.15, 'High Hip': 0.18, 'Hip': 0.26,
        'Thigh': 0.29, 'Calf': 0.32, 'Bicep': 0.28, 'Forearm': 0.26,
    },
    'busty': {
        'Height': 0.52, 'Fat': 0.38, 'Muscularity': 0.34, 'Across Shoulder': 0.24,
        'Underbust': 0.10, 'Chest': 0.31, 'Bust Span': 0.22, 'Shoulder to Apex': 0.21,
        'Front Interscye Length': 0.24, 'Waist': 0.09, 'High Hip': 0.17, 'Hip': 0.27,
        'Thigh': 0.22, 'Calf': 0.22, 'Bicep': 0.13,
    },
    'hourglass': {
        'Height': 0.54, 'Fat': 0.40, 'Muscularity': 0.34, 'Across Shoulder': 0.24,
        'Underbust': 0.10, 'Chest': 0.26, 'Bust Span': 0.22, 'Shoulder to Apex': 0.22,
        'Front Interscye Length': 0.22, 'Waist': 0.07, 'High Hip': 0.20, 'Hip': 0.33,
        'Thigh': 0.26, 'Calf': 0.22, 'Bicep': 0.13,
    },
    'curvy': {
        'Height': 0.48, 'Fat': 0.54, 'Muscularity': 0.28, 'Across Shoulder': 0.26,
        'Underbust': 0.18, 'Chest': 0.30, 'Bust Span': 0.26, 'Shoulder to Apex': 0.28,
        'Front Interscye Length': 0.26, 'Waist': 0.18, 'High Hip': 0.32, 'Hip': 0.42,
        'Thigh': 0.36, 'Calf': 0.28, 'Bicep': 0.20,
    },
    'shredded': {
        'Height': 0.66, 'Fat': 0.10, 'Muscularity': 0.90, 'Across Shoulder': 0.52,
        'Underbust': 0.30, 'Chest': 0.40, 'Front Interscye Length': 0.42,
        'Waist': 0.16, 'High Hip': 0.20, 'Hip': 0.26, 'Neck': 0.42,
        'Bicep': 0.50, 'Forearm': 0.46, 'Thigh': 0.42, 'Calf': 0.44,
    },
    'broad': {
        'Height': 0.70, 'Fat': 0.36, 'Muscularity': 0.78, 'Across Shoulder': 0.56,
        'Underbust': 0.36, 'Chest': 0.44, 'Front Interscye Length': 0.46, 'Waist': 0.30,
        'High Hip': 0.30, 'Hip': 0.34, 'Neck': 0.50, 'Bicep': 0.48,
        'Forearm': 0.44, 'Thigh': 0.40,
    },
    'soft': {
        'Height': 0.48, 'Fat': 0.70, 'Muscularity': 0.22, 'Across Shoulder': 0.36,
        'Underbust': 0.38, 'Chest': 0.46, 'Front Interscye Length': 0.38, 'Bust Span': 0.36,
        'Shoulder to Apex': 0.38, 'Waist': 0.42, 'High Hip': 0.48, 'Hip': 0.54,
        'Thigh': 0.48, 'Bicep': 0.36, 'Calf': 0.36,
    },
    'heavy': {
        'Height': 0.52, 'Fat': 0.88, 'Muscularity': 0.26, 'Across Shoulder': 0.52,
        'Underbust': 0.62, 'Chest': 0.68, 'Front Interscye Length': 0.56, 'Bust Span': 0.50,
        'Shoulder to Apex': 0.50, 'Waist': 0.68, 'High Hip': 0.70, 'Hip': 0.74,
        'Neck': 0.60, 'Thigh': 0.68, 'Calf': 0.58, 'Bicep': 0.56, 'Forearm': 0.50,
    },
    'tall': {
        'Height': 0.88, 'Fat': 0.28, 'Muscularity': 0.38, 'Across Shoulder': 0.30,
        'Underbust': 0.16, 'Chest': 0.20, 'Waist': 0.14, 'High Hip': 0.18,
        'Hip': 0.25, 'Inseam': 0.84, 'Upper Arm Length': 0.76, 'Lower Arm Length': 0.76,
        'Thigh': 0.22,
    },
}

EMOTE_CATALOG = [
    {'id': 'neutral', 'label': 'Neutral', 'animated': False},
    {'id': 'smile', 'label': 'Smile', 'animated': False},
    {'id': 'show_teeth', 'label': 'Show Teeth', 'animated': False},
    {'id': 'laughing', 'label': 'Laughing', 'animated': False},
    {'id': 'smirk', 'label': 'Smirk', 'animated': False},
    {'id': 'frown', 'label': 'Frown', 'animated': False},
    {'id': 'crying', 'label': 'Crying', 'animated': False},
    {'id': 'angry', 'label': 'Angry', 'animated': False},
    {'id': 'disgust', 'label': 'Disgust', 'animated': False},
    {'id': 'surprised', 'label': 'Surprised', 'animated': False},
    {'id': 'fear', 'label': 'Fear', 'animated': False},
    {'id': 'eyes_closed', 'label': 'Eyes Closed', 'animated': False},
    {'id': 'talk', 'label': 'Talk / Animate', 'animated': True},
]

# Asset path candidates & measured peak normalized position [0..1] per emote
EMOTE_ANIMS = {
    'smile': (
        [
            ANIM_ROOT + 'Facial_Poses/Happy/mhc_mh002_fmn_f_gpf_happy_s001',
            ANIM_ROOT + 'Expression_Loops/HappyA/mhc_mh002_fmn_f_facialloop_happy_f_s001',
        ],
        0.50,
    ),
    'show_teeth': (
        [
            '/Game/Animations/AS_Emote_ShowTeeth',
            ANIM_ROOT + 'Facial_Poses/Surprise/mhc_mh002_fmn_f_gpf_surprise_s001',
            ANIM_ROOT + 'Expression_Loops/HappyA/mhc_mh002_fmn_f_facialloop_happy_f_s001',
            ANIM_ROOT + 'Technical_Loops/FaceROM/mhc_mh001_fmn_rom_face',
        ],
        0.0,
    ),
    'laughing': (
        [
            ANIM_ROOT + 'Expression_Loops/HappyA/mhc_mh002_fmn_f_facialloop_happy_f_s001',
            ANIM_ROOT + 'Facial_Poses/Happy/mhc_mh002_fmn_f_gpf_happy_s001',
        ],
        0.600,
    ),
    'smirk': (
        [
            ANIM_ROOT + 'Expression_Loops/HappyB/ue_mh002_fmn_f_facialloop_happy_m_s001',
            ANIM_ROOT + 'Expression_Loops/HappyA/mhc_mh002_fmn_f_facialloop_happy_f_s001',
        ],
        0.838,
    ),
    'frown': (
        [
            ANIM_ROOT + 'Facial_Poses/Sad/mhc_mh002_fmn_f_gpf_sad_s001',
            ANIM_ROOT + 'Expression_Loops/SadA/mhc_mh002_fmn_f_facialloop_sad_f_s001',
        ],
        0.50,
    ),
    'crying': (
        [
            '/Game/Animations/AS_Emote_Crying',
            ANIM_ROOT + 'Expression_Loops/SadB/mhc_mh002_fmn_f_facialloop_sad_m_s001',
            ANIM_ROOT + 'Expression_Loops/SadA/mhc_mh002_fmn_f_facialloop_sad_f_s001',
            ANIM_ROOT + 'Facial_Poses/Sad/mhc_mh002_fmn_f_gpf_sad_s001',
        ],
        0.0,
    ),
    'angry': (
        [
            ANIM_ROOT + 'Expression_Loops/AngerA/mhc_mh002_fmn_f_facialloop_angry_f_s001',
            ANIM_ROOT + 'Facial_Poses/Anger/mhc_mh002_fmn_f_gpf_anger_s001',
        ],
        0.450,
    ),
    'disgust': (
        [
            ANIM_ROOT + 'Expression_Loops/AngerB/mhc_mh002_fmn_f_facialloop_angry_m_s001',
            ANIM_ROOT + 'Facial_Poses/Anger/mhc_mh002_fmn_f_gpf_anger_s001',
        ],
        0.275,
    ),
    'surprised': (
        [
            ANIM_ROOT + 'Facial_Poses/Surprise/mhc_mh002_fmn_f_gpf_surprise_s001',
            ANIM_ROOT + 'Expression_Loops/SurpriseA/mhc_mh002_fmn_f_facialloop_surprise_f_s001',
        ],
        0.50,
    ),
    'fear': (
        [
            ANIM_ROOT + 'Expression_Loops/FearA/mhc_mh002_fmn_f_facialloop_fear_f_s001',
            ANIM_ROOT + 'Facial_Poses/Fear/mhc_mh002_fmn_f_gpf_fear_s001',
        ],
        0.225,
    ),
    'eyes_closed': (
        [
            ANIM_ROOT + 'Technical_Loops/FaceROM/mhc_mh001_fmn_rom_face',
            ANIM_ROOT + 'Technical_Loops/Idle/mhc_mh001_fmn_f_idle',
        ],
        0.385,
    ),
    'talk': (
        [
            ANIM_ROOT + 'Technical_Loops/FaceROM/mhc_mh001_fmn_rom_face',
            ANIM_ROOT + 'Expression_Loops/HappyA/mhc_mh002_fmn_f_facialloop_happy_f_s001',
        ],
        0.060,
    ),
}

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
UI_DIR = os.path.join(PROJECT_ROOT, 'UI')
THUMBS_DIR = os.path.join(PROJECT_ROOT, 'Thumbnails')
GROOM_THUMBS_DIR = os.path.join(THUMBS_DIR, 'Grooms')
CHARS_FS = os.path.join(PROJECT_ROOT, 'Content', 'Characters')
EXPORTS_DIR = os.path.join(PROJECT_ROOT, 'Exports')
PHOTOS_DIR = os.path.join(PROJECT_ROOT, 'Photos')
TMP_DIR = os.path.join(PROJECT_ROOT, 'Saved', 'FaceStudioTmp')
UNDO_OVERLAYS_DIR = os.path.join(TMP_DIR, 'undo_overlays')
PROFILE_FILE = os.path.join(PROJECT_ROOT, 'creator.json')
GRAPHICS_SETTINGS_FILE = os.path.join(PROJECT_ROOT, 'graphics_settings.json')

os.makedirs(CHARS_FS, exist_ok=True)
os.makedirs(EXPORTS_DIR, exist_ok=True)
os.makedirs(PHOTOS_DIR, exist_ok=True)
os.makedirs(TMP_DIR, exist_ok=True)
os.makedirs(UNDO_OVERLAYS_DIR, exist_ok=True)


def _log(msg):
    unreal.log(f'[CFS] {msg}')


def _safe_name(raw):
    clean = re.sub(r'[^A-Za-z0-9_-]+', '_', (raw or '').strip()).strip('_')
    return clean or 'Character01'


def _allocate_unique_char_name(raw_name):
    """Allocate a guaranteed-unique character folder/asset name (auto-suffix _2, _3, ...)."""
    base = _safe_name(raw_name)
    cand = base
    idx = 2
    eal = _eal()
    while os.path.exists(os.path.join(CHARS_FS, cand)) or eal.does_asset_exist(f'{CHARS_ROOT}{cand}/MHC_{cand}'):
        cand = f'{base}_{idx}'
        idx += 1
    return cand


def _normalize_yaw(yaw):
    """Wrap yaw continuously into [-180, 180) so 360-degree head orbiting never hits a wall."""
    return ((float(yaw) + 180.0) % 360.0) - 180.0


def _release_rt(rt):
    if rt is not None:
        try:
            if hasattr(unreal.RenderingLibrary, 'release_render_target2d'):
                unreal.RenderingLibrary.release_render_target2d(rt)
        except Exception:
            pass


def _collect_garbage():
    try:
        unreal.SystemLibrary.collect_garbage()
    except Exception:
        pass


def _clean_creator(raw):
    clean = re.sub(r'[^A-Za-z0-9 _.-]+', '', (raw or '').strip())
    return re.sub(r'\s+', ' ', clean).strip()[:40]


def _safe_creator_slug(raw):
    return re.sub(r'[^A-Za-z0-9_-]+', '_', (raw or '').strip()).strip('_')[:32]


def _clamp(v, lo, hi):
    return max(lo, min(hi, float(v)))


def _world():
    return unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_editor_world()


def _sub():
    return unreal.get_editor_subsystem(unreal.MetaHumanCharacterEditorSubsystem)


def _eas():
    return unreal.get_editor_subsystem(unreal.EditorActorSubsystem)


def _eal():
    return unreal.EditorAssetLibrary


def _exec_cmd(cmd):
    try:
        unreal.SystemLibrary.execute_console_command(_world(), cmd)
    except Exception:
        pass


def _finish_groom_bindings_cmd():
    """Flush async UE 5.9 groom binding compilations cleanly via Editor console commands."""
    _exec_cmd('Editor.AsyncGroomBindingCompilationFinishAll')
    _exec_cmd('Editor.AsyncAssetCompilationFinishAll')
    _exec_cmd('Editor.AsyncGroomBindingCompilationFinishAll')


def _assemble_for_preview_sync(ch):
    """Run UE 5.9 assemble_for_preview cleanly (never disable Editor.AsyncGroomBindingCompilation)."""
    _sub().assemble_for_preview(character=ch)
    _finish_groom_bindings_cmd()


def _apply_groom_card_mode(actor, use_cards, force_dirty=False):
    """Keep GroomComponents in smooth Strands mode (lightweight laptop mode uses HairStrands LOD bias instead of glitchy Hair Cards)."""
    if actor is None:
        return
    want = False
    try:
        grooms = list(actor.get_components_by_class(unreal.GroomComponent))
    except Exception:
        return
    for g in grooms:
        if g is None:
            continue
        changed = False
        try:
            cur = bool(g.get_editor_property('use_cards'))
            if cur != want:
                g.set_editor_property('use_cards', want)
                changed = True
        except Exception:
            try:
                g.set_editor_property('use_cards', want)
                changed = True
            except Exception:
                pass
        if changed or force_dirty:
            try:
                if hasattr(g, 'mark_render_state_dirty'):
                    g.mark_render_state_dirty()
            except Exception:
                pass


def _param_type_kind(p):
    """Inspect MetaHumanCharacterInstanceParameterType before reading/writing to avoid C++ type-mismatch errors."""
    try:
        tname = _enum_name(p.type).upper()
    except Exception:
        return 'UNKNOWN'
    if 'FLOAT' in tname:
        return 'FLOAT'
    if 'COLOR' in tname:
        return 'COLOR'
    if 'BOOL' in tname:
        return 'BOOL'
    if 'INT' in tname:
        return 'INT'
    return tname


def _find_char_uasset(char_dir, char_name):
    """Return the primary character .uasset filename in char_dir, preferring MHC_<char_name>.uasset."""
    if not os.path.isdir(char_dir):
        return None
    uassets = [f for f in os.listdir(char_dir) if f.lower().endswith('.uasset')]
    if not uassets:
        return None
    want = f'mhc_{char_name}.uasset'.lower()
    for fn in uassets:
        if fn.lower() == want:
            return fn
    # Avoid tiny ObjectRedirector .uassets by choosing the largest file
    uassets.sort(key=lambda fn: (-os.path.getsize(os.path.join(char_dir, fn)), fn.lower()))
    return uassets[0]


def _undo_key_for_spec(prefix, spec):
    """Build a deterministic per-control undo key so editing different controls creates distinct undo steps."""
    parts = []
    if isinstance(spec, dict):
        for k in sorted(spec.keys()):
            if k in ('draft', 'unlock_ranges', 'unlock_body_ranges'):
                continue
            v = spec[k]
            if isinstance(v, dict):
                for sk in sorted(v.keys()):
                    sv = v[sk]
                    if isinstance(sv, dict):
                        for ssk in sorted(sv.keys()):
                            parts.append(f'{k}.{sk}.{ssk}')
                    else:
                        parts.append(f'{k}.{sk}')
            else:
                parts.append(str(k))
    return f"{prefix}:{','.join(parts)}" if parts else prefix


class PayloadTooLargeError(Exception):
    pass


def _enum_by_name(enum_cls, name, default=None):
    """Match Unreal Python snake_case/PascalCase enum members ignoring underscores and non-alphanumerics."""
    if name is None:
        return default
    key = re.sub(r'[^A-Z0-9]', '', str(name).strip().upper())
    if not key:
        return default
    for attr in dir(enum_cls):
        if attr.startswith('_'):
            continue
        if re.sub(r'[^A-Z0-9]', '', attr.upper()) == key:
            return getattr(enum_cls, attr)
    return default


def _enum_name(val):
    if hasattr(val, 'name'):
        return str(val.name)
    s = str(val).split('.')[-1]
    return s.split(':')[0].strip(' >')


def _linear_from_hex(hex_str):
    s = (hex_str or '#ffffff').strip().lstrip('#')
    if len(s) == 3:
        s = ''.join(c * 2 for c in s)
    if len(s) != 6:
        return unreal.LinearColor(1.0, 1.0, 1.0, 1.0)
    r, g, b = [int(s[i:i + 2], 16) / 255.0 for i in (0, 2, 4)]

    def to_lin(c):
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    return unreal.LinearColor(to_lin(r), to_lin(g), to_lin(b), 1.0)


def _hex_from_linear(lc):
    def to_srgb(c):
        c = max(0.0, min(1.0, float(c)))
        return c * 12.92 if c <= 0.0031308 else 1.055 * (c ** (1.0 / 2.4)) - 0.055

    r = int(round(to_srgb(lc.r) * 255))
    g = int(round(to_srgb(lc.g) * 255))
    b = int(round(to_srgb(lc.b) * 255))
    return f'#{r:02x}{g:02x}{b:02x}'


def _warmth_to_rgb(warmth):
    """Map key_warmth in [-1..+1] along a smooth cool-daylight-tungsten Kelvin curve."""
    w = _clamp(warmth, -1.0, 1.0)
    if w >= 0.0:
        return (1.0, 0.98 - 0.18 * w, 0.96 - 0.38 * w)
    cw = -w
    return (1.0 - 0.22 * cw, 0.98 - 0.06 * cw, 1.0)


def _rgb_tuple_from_hex(hex_str, default=(1.0, 1.0, 1.0)):
    s = (hex_str or '').strip().lstrip('#')
    if len(s) == 3:
        s = ''.join(c * 2 for c in s)
    if len(s) != 6:
        return default
    try:
        return (int(s[0:2], 16) / 255.0, int(s[2:4], 16) / 255.0, int(s[4:6], 16) / 255.0)
    except ValueError:
        return default


def _vec4(x, y, z, w=1.0):
    cls = getattr(unreal, 'Vector4', None)
    if cls is not None:
        return cls(float(x), float(y), float(z), float(w))
    return unreal.LinearColor(float(x), float(y), float(z), float(w))


def _vec_cross(a, b):
    return unreal.Vector(
        a.y * b.z - a.z * b.y,
        a.z * b.x - a.x * b.z,
        a.x * b.y - a.y * b.x,
    )


def _friendly_groom_name(item_id):
    s = item_id
    for pref in ('WI_Hair_', 'WI_Eyebrows_', 'WI_Eyelashes_', 'WI_Beard_', 'WI_Goatee_', 'WI_Mustache_', 'WI_Peachfuzz_', 'WI_'):
        if s.startswith(pref):
            s = s[len(pref):]
            break
    m = re.match(r'^([LMS])_(.+)$', s)
    length_map = {'L': 'Long', 'M': 'Medium', 'S': 'Short'}
    prefix = ''
    if m:
        prefix = length_map[m.group(1)] + ' '
        s = m.group(2)
    s = re.sub(r'([a-z0-9])([A-Z])', r'\1 \2', s).replace('_', ' ')
    return (prefix + s).strip()


def encode_face_code(payload_dict):
    """Encode a character state dictionary into a compact CFS1-<base64url(zlib)> share code."""
    raw = json.dumps(payload_dict, separators=(',', ':'), ensure_ascii=True).encode('utf-8')
    comp = zlib.compress(raw, level=9)
    b64 = base64.urlsafe_b64encode(comp).decode('ascii').rstrip('=')
    return f'CFS1-{b64}'


def decode_face_code(code_str):
    """Decode and validate a CFS1-... shareable face code with strict 2 MB zip-bomb defense."""
    s = (code_str or '').strip()
    if not s.startswith('CFS1-'):
        raise ValueError('That Face Code needs to start with CFS1-. Please copy the full code and try again.')
    b64 = s[5:].strip()
    if len(b64) > 512 * 1024:
        raise ValueError('That Face Code is too large to import safely.')
    pad = '=' * ((4 - (len(b64) % 4)) % 4)
    try:
        raw_comp = base64.urlsafe_b64decode((b64 + pad).encode('ascii'))
        decomp = zlib.decompressobj()
        raw = decomp.decompress(raw_comp, MAX_FACE_CODE_DECOMPRESSED_BYTES + 1)
        if len(raw) > MAX_FACE_CODE_DECOMPRESSED_BYTES or decomp.unconsumed_tail:
            raise ValueError('That Face Code exceeds the safe 2 MB size limit.')
        data = json.loads(raw.decode('utf-8'))
    except ValueError:
        raise
    except Exception as exc:
        _log(f'Face Code decode failed: {exc}')
        raise ValueError('That Face Code looks incomplete or damaged. Please copy the full code and try again.') from exc
    if not isinstance(data, dict):
        raise ValueError('That Face Code could not be read. Please copy the full code and try again.')
    return data


def _sample_key_color_from_corners(get_rgb_fn, w, h):
    """Auto-sample rendered green-screen background RGB from image corners (adapts to ACES tone mapping)."""
    pts = [
        (min(4, w - 1), min(4, h - 1)),
        (max(0, w - 5), min(4, h - 1)),
        (min(4, w - 1), max(0, h - 5)),
        (max(0, w - 5), max(0, h - 5)),
        (w // 2, min(4, h - 1)),
    ]
    greens = []
    for x, y in pts:
        r, g, b = get_rgb_fn(x, y)
        if g > r + 28 and g > b + 16:
            greens.append((r, g, b))
    if not greens:
        return (0.0, 177.0, 64.0)
    greens.sort(key=lambda t: t[1])
    mid = greens[len(greens) // 2]
    return (float(mid[0]), float(mid[1]), float(mid[2]))


def _png_pack_chunk(ctype, data):
    return struct.pack('>I', len(data)) + ctype + data + struct.pack('>I', zlib.crc32(ctype + data) & 0xffffffff)


def _chroma_key_png_file(png_path):
    """Apply fast YCbCr green-screen chroma key + green spill suppression in-place, saving transparent RGBA PNG."""
    if not os.path.isfile(png_path):
        return False

    # Fast path 1: numpy + PIL (~25ms for 1080p, ~90ms for 4K)
    try:
        import numpy as np
        from PIL import Image
        im = Image.open(png_path).convert('RGBA')
        arr = np.asarray(im, dtype=np.float32)
        h, w = arr.shape[:2]
        kr, kg, kb = _sample_key_color_from_corners(lambda x, y: (arr[y, x, 0], arr[y, x, 1], arr[y, x, 2]), w, h)
        kcb = -0.168736 * kr - 0.331264 * kg + 0.500000 * kb + 128.0
        kcr = 0.500000 * kr - 0.418688 * kg - 0.081312 * kb + 128.0

        r = arr[:, :, 0]
        g = arr[:, :, 1]
        b = arr[:, :, 2]
        cb = -0.168736 * r - 0.331264 * g + 0.500000 * b + 128.0
        cr = 0.500000 * r - 0.418688 * g - 0.081312 * b + 128.0
        cd = np.hypot(cb - kcb, cr - kcr)

        max_rb = np.maximum(r, b)
        g_excess = g - max_rb
        t_lo = 26.0
        t_hi = 56.0
        alpha = np.clip((cd - t_lo) / (t_hi - t_lo), 0.0, 1.0)
        # Never cut out non-green foreground pixels
        alpha = np.where(g_excess <= 8.0, 1.0, alpha)

        # Green spill suppression on semi-transparent edges & wispy hair fringe
        spill_w = np.clip(1.0 - (cd - t_lo) / (t_hi * 1.6 - t_lo), 0.0, 1.0)
        spill_mask = (g_excess > 0.0) & (spill_w > 0.0)
        g_clean = np.where(spill_mask, g - g_excess * np.minimum(1.0, spill_w * 0.98), g)

        out = np.empty_like(arr, dtype=np.uint8)
        out[:, :, 0] = np.clip(r, 0, 255).astype(np.uint8)
        out[:, :, 1] = np.clip(g_clean, 0, 255).astype(np.uint8)
        out[:, :, 2] = np.clip(b, 0, 255).astype(np.uint8)
        out[:, :, 3] = np.clip(alpha * 255.0, 0, 255).astype(np.uint8)
        Image.fromarray(out, 'RGBA').save(png_path, format='PNG', compress_level=6)
        return True
    except Exception:
        pass

    # Fallback 2: pure-Python RGBA PNG reader/writer (zero external dependencies)
    try:
        raw = open(png_path, 'rb').read()
        if raw[:8] != b'\x89PNG\r\n\x1a\n':
            return False
        pos = 8
        w = h = bit_depth = color_type = 0
        idat_chunks = []
        while pos + 8 <= len(raw):
            clen = struct.unpack_from('>I', raw, pos)[0]
            ctype = raw[pos + 4:pos + 8]
            cdata = raw[pos + 8:pos + 8 + clen]
            pos += 12 + clen
            if ctype == b'IHDR':
                w, h, bit_depth, color_type, _cm, _fm, interlace = struct.unpack('>IIBBBBB', cdata)
                if bit_depth != 8 or interlace != 0 or color_type not in (2, 6):
                    return False
            elif ctype == b'IDAT':
                idat_chunks.append(cdata)
            elif ctype == b'IEND':
                break
        if w <= 0 or h <= 0 or not idat_chunks:
            return False

        bpp = 4 if color_type == 6 else 3
        stride = w * bpp
        decomp = zlib.decompress(b''.join(idat_chunks))
        rows = []
        prev = bytearray(stride)
        idx = 0
        for _y in range(h):
            ftype = decomp[idx]
            idx += 1
            row = bytearray(decomp[idx:idx + stride])
            idx += stride
            if ftype == 1:
                for i in range(bpp, stride):
                    row[i] = (row[i] + row[i - bpp]) & 0xff
            elif ftype == 2:
                for i in range(stride):
                    row[i] = (row[i] + prev[i]) & 0xff
            elif ftype == 3:
                for i in range(stride):
                    a = row[i - bpp] if i >= bpp else 0
                    row[i] = (row[i] + ((a + prev[i]) >> 1)) & 0xff
            elif ftype == 4:
                for i in range(stride):
                    a = row[i - bpp] if i >= bpp else 0
                    b = prev[i]
                    c = prev[i - bpp] if i >= bpp else 0
                    p = a + b - c
                    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                    pr = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                    row[i] = (row[i] + pr) & 0xff
            rows.append(row)
            prev = row

        kr, kg, kb = _sample_key_color_from_corners(
            lambda x, y: (rows[y][x * bpp], rows[y][x * bpp + 1], rows[y][x * bpp + 2]), w, h
        )
        kcb = -0.168736 * kr - 0.331264 * kg + 0.500000 * kb + 128.0
        kcr = 0.500000 * kr - 0.418688 * kg - 0.081312 * kb + 128.0
        t_lo = 26.0
        t_hi = 56.0
        inv_span = 1.0 / (t_hi - t_lo)
        inv_spill = 1.0 / (t_hi * 1.35 - t_lo)
        hypot = math.hypot

        out_scan = bytearray()
        for row in rows:
            out_row = bytearray(1 + w * 4)
            out_row[0] = 0
            oi = 1
            for x in range(w):
                si = x * bpp
                r = row[si]
                g = row[si + 1]
                b = row[si + 2]
                max_rb = r if r >= b else b
                g_ex = g - max_rb
                if g_ex <= 8:
                    out_row[oi] = r
                    out_row[oi + 1] = g
                    out_row[oi + 2] = b
                    out_row[oi + 3] = 255
                else:
                    cb = -0.168736 * r - 0.331264 * g + 0.500000 * b + 128.0
                    cr = 0.500000 * r - 0.418688 * g - 0.081312 * b + 128.0
                    cd = hypot(cb - kcb, cr - kcr)
                    if cd <= t_lo:
                        a_val = 0
                    elif cd >= t_hi:
                        a_val = 255
                    else:
                        a_val = int((cd - t_lo) * inv_span * 255.0)
                    sp = 1.0 - (cd - t_lo) * inv_spill
                    if sp > 0.0:
                        if sp > 1.0:
                            sp = 1.0
                        g_new = int(g - g_ex * (sp * 0.94))
                        g = 0 if g_new < 0 else (255 if g_new > 255 else g_new)
                    out_row[oi] = r
                    out_row[oi + 1] = g
                    out_row[oi + 2] = b
                    out_row[oi + 3] = a_val
                oi += 4
            out_scan.extend(out_row)

        ihdr = struct.pack('>IIBBBBB', w, h, 8, 6, 0, 0, 0)
        comp = zlib.compress(bytes(out_scan), level=6)
        out_png = b'\x89PNG\r\n\x1a\n' + _png_pack_chunk(b'IHDR', ihdr) + _png_pack_chunk(b'IDAT', comp) + _png_pack_chunk(b'IEND', b'')
        with open(png_path, 'wb') as fh:
            fh.write(out_png)
        return True
    except Exception as exc:
        _log(f'Chroma-key PNG note: {exc}')
        return False


def _scale_patch_blend_pca(coeffs, rng, scale_lo=1.15, scale_hi=1.65, jitter=0.32):
    """Safely amplify/jitter ONLY the PCA weights inside UE 5.9's serialized PatchBlendModel vector.

    PatchBlendModel::State::SerializeToVector layout:
      [0] = numPatches (int stored as float)
      for each patch p:
        8 floats: scale(1), quat(4), translation(3)
        1 float:  pcaWeightsCount (int stored as float)
        pcaWeightsCount floats: PCA coefficients
    Preserves all structural counts and patch transforms so DeserializeFromVector never fails.
    """
    out = [float(x) for x in coeffs]
    if len(out) < 10:
        return out
    num_patches = int(round(out[0]))
    if num_patches <= 0 or num_patches > 128:
        return out
    out[0] = float(num_patches)
    idx = 1
    for _p in range(num_patches):
        if idx + 9 > len(out):
            return list(coeffs)
        idx += 8  # leave scale, quat, translation untouched
        cnt = int(round(out[idx]))
        if cnt <= 0 or idx + 1 + cnt > len(out):
            return list(coeffs)
        out[idx] = float(cnt)
        idx += 1
        for k in range(cnt):
            v = out[idx + k] * rng.uniform(scale_lo, scale_hi) + rng.uniform(-jitter, jitter)
            out[idx + k] = _clamp(v, -4.5, 4.5)
        idx += cnt
    return out


def _blend_patch_blend_pca(base_coeffs, weighted_coeffs):
    """Blend ONLY PCA shape weights from weighted preset vectors onto base_coeffs.

    Preserves base_coeffs's exact patch scale/rotation/translation so blending tall male and
    short female presets NEVER detaches the head from the body's neck height.
    """
    out = [float(x) for x in base_coeffs]
    valid = [(c, float(w)) for c, w in weighted_coeffs if c and len(c) == len(out) and float(w) > 0.0]
    if not valid or len(out) < 10:
        return out
    tot_w = sum(w for _c, w in valid)
    num_patches = int(round(out[0]))
    if num_patches <= 0 or num_patches > 128 or tot_w <= 0.0:
        return out
    out[0] = float(num_patches)
    idx = 1
    for _p in range(num_patches):
        if idx + 9 > len(out):
            return list(base_coeffs)
        idx += 8  # keep current character's patch scale/quat/translation anchored to body neck!
        cnt = int(round(out[idx]))
        if cnt <= 0 or idx + 1 + cnt > len(out):
            return list(base_coeffs)
        out[idx] = float(cnt)
        idx += 1
        for k in range(cnt):
            out[idx + k] = sum(float(c[idx + k]) * w for c, w in valid) / tot_w
        idx += cnt
    return out


def _pack_face_coeffs_b64(coeffs):
    """Compactly pack UE 5.9 PatchBlendModel face coefficients into base64url binary (~3x smaller than JSON)."""
    if not coeffs or len(coeffs) < 10:
        return ''
    num_patches = int(round(coeffs[0]))
    if num_patches <= 0 or num_patches > 128:
        return ''
    buf = bytearray()
    buf += struct.pack('<B', num_patches)
    idx = 1
    for _p in range(num_patches):
        if idx + 9 > len(coeffs):
            return ''
        # 8 transform floats stored as exact float32
        buf += struct.pack('<8f', *[float(coeffs[idx + j]) for j in range(8)])
        idx += 8
        cnt = int(round(coeffs[idx]))
        if cnt <= 0 or idx + 1 + cnt > len(coeffs):
            return ''
        buf += struct.pack('<H', cnt)
        idx += 1
        # PCA weights quantized cleanly to int16 (step 0.001, range +/-32.7)
        q = [max(-32767, min(32767, int(round(float(coeffs[idx + k]) * 1000.0)))) for k in range(cnt)]
        buf += struct.pack(f'<{cnt}h', *q)
        idx += cnt
    return base64.urlsafe_b64encode(bytes(buf)).decode('ascii').rstrip('=')


def _unpack_face_coeffs_b64(b64_str):
    """Unpack compact base64url binary PatchBlendModel face coefficients back into UE float list."""
    if not b64_str:
        return []
    pad = '=' * ((4 - (len(b64_str) % 4)) % 4)
    raw = base64.urlsafe_b64decode((b64_str + pad).encode('ascii'))
    pos = 0
    num_patches = struct.unpack_from('<B', raw, pos)[0]
    pos += 1
    out = [float(num_patches)]
    for _p in range(num_patches):
        xf = struct.unpack_from('<8f', raw, pos)
        pos += 32
        out.extend(xf)
        cnt = struct.unpack_from('<H', raw, pos)[0]
        pos += 2
        out.append(float(cnt))
        qs = struct.unpack_from(f'<{cnt}h', raw, pos)
        pos += cnt * 2
        out.extend(q / 1000.0 for q in qs)
    return out


def _compute_sculpt_delta(region, control, dv, scale_cm, entry, bounds):
    """Compute anatomical (d_lat, d_fwd, d_z) delta in cm for a landmark inside a region.

    entry: dict with keys i, side, dz, alat_cm, d_fwd, is_left, zn, alat
    bounds: dict with z_min, z_max, l_min, l_max, f_min, f_max
    """
    side = entry['side']
    z_span = max(0.25, bounds['z_max'] - bounds['z_min'])
    l_span = max(0.25, bounds['l_max'] - bounds['l_min'])
    f_span = max(0.25, bounds['f_max'] - bounds['f_min'])
    rz = _clamp((entry['dz'] - bounds['z_min']) / z_span, 0.0, 1.0)
    rl = _clamp((entry['alat_cm'] - bounds['l_min']) / l_span, 0.0, 1.0)
    rf = _clamp((entry['d_fwd'] - bounds['f_min']) / f_span, 0.0, 1.0)

    def smooth_hi(val, edge):
        return _clamp((val - edge) / max(0.05, 1.0 - edge), 0.0, 1.0)

    def smooth_lo(val, edge):
        return _clamp((edge - val) / max(0.05, edge), 0.0, 1.0)

    def bell(val, center, width=0.28):
        return math.exp(-((val - center) / max(0.05, width)) ** 2)

    d_lat = d_fwd = d_z = 0.0
    s = dv * scale_cm

    # --- EARS ---
    if region == 'ears':
        if control == 'size':
            d_lat = s * 0.75 * side * (0.4 + 0.6 * rl)
            d_z = s * 0.95 * (rz - 0.48) * 1.8
            d_fwd = -s * 0.35 * (1.0 - rf)
        elif control == 'protrusion':
            d_lat = s * 1.15 * side * (0.35 + 0.65 * rl)
        elif control == 'height':
            d_z = s * 1.0
        elif control == 'lobe':
            w = smooth_lo(rz, 0.45)
            d_z = -s * 1.05 * w
            d_lat = s * 0.35 * side * w
        elif control == 'helix_height':
            w = smooth_hi(rz, 0.50)
            d_z = s * 1.15 * w
        elif control == 'helix_point':
            # Elf / goblin upper-outer ear tip projection!
            w = smooth_hi(rz, 0.52) * (0.35 + 0.65 * rl)
            d_z = s * 1.15 * w
            d_lat = s * 0.95 * side * w
            d_fwd = -s * 0.85 * w
        elif control == 'mid_protrusion':
            w = bell(rz, 0.50, 0.32)
            d_lat = s * 1.15 * side * w
        elif control == 'ear_width':
            d_lat = s * 0.85 * side * rl
            d_fwd = -s * 0.65 * (1.0 - rf)
        elif control == 'lobe_drop':
            w = smooth_lo(rz, 0.42)
            d_z = -s * 1.2 * w
        elif control == 'lobe_width':
            w = smooth_lo(rz, 0.42)
            d_lat = s * 0.95 * side * w
            d_fwd = s * 0.25 * w
        elif control == 'ear_tilt':
            t = (rz - 0.5) * 2.0
            d_fwd = -s * 0.85 * t
            d_lat = s * 0.45 * side * t
        else:
            d_lat = s * 0.6 * side
        return d_lat, d_fwd, d_z

    # --- BROWS ---
    if region == 'brows':
        if control == 'height':
            d_z = s * 1.0
        elif control == 'arch':
            d_z = s * 1.05 * (bell(rl, 0.62, 0.30) - 0.18 * smooth_lo(rl, 0.30))
        elif control in ('depth', 'ridge_depth'):
            d_fwd = s * 1.0
        elif control == 'width':
            d_lat = s * 0.95 * side * (0.25 + 0.75 * rl)
        elif control == 'inner_height':
            w = smooth_lo(rl, 0.48)
            d_z = s * 1.1 * w
        elif control == 'mid_arch':
            w = bell(rl, 0.55, 0.26)
            d_z = s * 1.15 * w
        elif control == 'outer_tail':
            w = smooth_hi(rl, 0.52)
            d_z = s * 1.15 * w
        elif control == 'inner_spacing':
            w = smooth_lo(rl, 0.50)
            d_lat = s * 0.95 * side * w
        elif control == 'brow_length':
            w = smooth_hi(rl, 0.45)
            d_lat = s * 1.05 * side * w
        else:
            d_z = s * 0.8
        return d_lat, d_fwd, d_z

    # --- EYES ---
    if region == 'eyes':
        if control == 'size':
            d_z = s * 0.95 * (rz - 0.5) * 1.8
            d_lat = s * 0.55 * side * (rl - 0.45) * 1.6
        elif control == 'height':
            d_z = s * 0.95
        elif control == 'spacing':
            d_lat = s * 0.95 * side
        elif control == 'tilt':
            d_z = s * 0.95 * (rl - 0.45) * 1.8
        elif control in ('depth', 'socket_depth'):
            d_fwd = s * 0.95
        elif control == 'upper_lid':
            w = smooth_hi(rz, 0.45)
            d_z = s * 1.05 * w
        elif control == 'lower_lid':
            w = smooth_lo(rz, 0.55)
            d_z = -s * 1.05 * w
        elif control == 'inner_height':
            w = smooth_lo(rl, 0.45)
            d_z = s * 1.05 * w
        elif control == 'outer_tilt':
            w = smooth_hi(rl, 0.55)
            d_z = s * 1.15 * w
        elif control == 'inner_spacing':
            w = smooth_lo(rl, 0.52)
            d_lat = s * 0.95 * side * w
        elif control == 'outer_width':
            w = smooth_hi(rl, 0.48)
            d_lat = s * 1.0 * side * w
        else:
            d_z = s * 0.7
        return d_lat, d_fwd, d_z

    # --- NOSE ---
    if region == 'nose':
        if control == 'width':
            d_lat = s * 0.95 * side * (0.2 + 0.8 * rl)
        elif control == 'height':
            d_z = s * 0.95
        elif control == 'depth':
            d_fwd = s * 1.0
        elif control == 'upturn':
            w = smooth_lo(rz, 0.58)
            d_z = s * 0.95 * w
            d_fwd = s * 0.30 * w
        elif control == 'size':
            d_lat = s * 0.75 * side * (0.2 + 0.8 * rl)
            d_z = s * 0.75 * (rz - 0.5) * 1.5
            d_fwd = s * 0.85
        elif control == 'bridge_width':
            w = smooth_hi(rz, 0.48)
            d_lat = s * 0.95 * side * w * (0.25 + 0.75 * rl)
        elif control == 'bridge_height':
            w = smooth_hi(rz, 0.48)
            d_z = s * 0.95 * w
        elif control == 'bridge_bump':
            w = bell(rz, 0.68, 0.25) * (1.0 - 0.55 * rl)
            d_fwd = s * 1.15 * w
        elif control == 'tip_width':
            w = smooth_lo(rz, 0.50) * (0.4 + 0.6 * rf)
            d_lat = s * 0.95 * side * w
        elif control == 'tip_upturn':
            w = smooth_lo(rz, 0.48) * (0.45 + 0.55 * rf)
            d_z = s * 1.1 * w
        elif control == 'tip_depth':
            w = smooth_lo(rz, 0.48) * (0.5 + 0.5 * rf) * (1.0 - 0.4 * rl)
            d_fwd = s * 1.15 * w
        elif control == 'nostril_width':
            w = smooth_lo(rz, 0.45) * smooth_hi(rl, 0.25)
            d_lat = s * 1.05 * side * w
        elif control == 'nostril_flare':
            w = smooth_lo(rz, 0.45) * smooth_hi(rl, 0.25)
            d_lat = s * 0.75 * side * w
            d_z = s * 0.65 * w
        elif control == 'base_depth':
            w = smooth_lo(rz, 0.40)
            d_fwd = s * 1.05 * w
        else:
            d_fwd = s * 0.8
        return d_lat, d_fwd, d_z

    # --- CHEEKS ---
    if region == 'cheeks':
        if control == 'width':
            d_lat = s * 1.0 * side
        elif control == 'height':
            d_z = s * 1.0
        elif control in ('depth', 'cheek_depth'):
            d_fwd = s * 1.0
        elif control == 'upper_width':
            w = smooth_hi(rz, 0.46)
            d_lat = s * 1.1 * side * w
        elif control == 'upper_height':
            w = smooth_hi(rz, 0.46)
            d_z = s * 1.05 * w
        elif control == 'upper_depth':
            w = smooth_hi(rz, 0.46)
            d_fwd = s * 1.1 * w
        elif control == 'lower_fullness':
            w = smooth_lo(rz, 0.56)
            d_lat = s * 0.85 * side * w
            d_fwd = s * 0.75 * w
        else:
            d_lat = s * 0.8 * side
        return d_lat, d_fwd, d_z

    # --- LIPS ---
    if region == 'lips':
        if control == 'fullness':
            d_z = s * 1.05 * (1.0 if rz >= 0.5 else -1.0)
            d_fwd = s * 0.45
        elif control == 'width':
            d_lat = s * 1.0 * side * (0.2 + 0.8 * rl)
        elif control == 'height':
            d_z = s * 0.95
        elif control == 'smile':
            d_z = s * 1.05 * (rl ** 1.35)
        elif control == 'depth':
            d_fwd = s * 0.95
        elif control == 'upper_fullness':
            w = smooth_hi(rz, 0.46)
            d_z = s * 1.05 * w
            d_fwd = s * 0.45 * w
        elif control == 'lower_fullness':
            w = smooth_lo(rz, 0.54)
            d_z = -s * 1.05 * w
            d_fwd = s * 0.45 * w
        elif control == 'cupids_bow':
            w = smooth_hi(rz, 0.50) * smooth_lo(rl, 0.55)
            d_z = s * 1.15 * w
            d_fwd = s * 0.25 * w
        elif control == 'upper_depth':
            w = smooth_hi(rz, 0.46)
            d_fwd = s * 1.05 * w
        elif control == 'lower_depth':
            w = smooth_lo(rz, 0.54)
            d_fwd = s * 1.05 * w
        elif control == 'corner_width':
            w = smooth_hi(rl, 0.42)
            d_lat = s * 1.1 * side * w
        elif control == 'corner_smile':
            w = smooth_hi(rl, 0.42)
            d_z = s * 1.15 * w
        elif control == 'corner_depth':
            w = smooth_hi(rl, 0.42)
            d_fwd = s * 1.05 * w
        elif control == 'philtrum':
            # Positive = longer philtrum (shifts upper lip edge downward)
            w = smooth_hi(rz, 0.55) * smooth_lo(rl, 0.65)
            d_z = -s * 1.05 * w
        else:
            d_fwd = s * 0.7
        return d_lat, d_fwd, d_z

    # --- JAW ---
    if region == 'jaw':
        if control == 'width':
            d_lat = s * 1.0 * side
        elif control == 'height':
            d_z = s * 0.95
        elif control == 'depth':
            d_fwd = s * 0.95
        elif control == 'angle_width':
            w = max(smooth_lo(rf, 0.55), smooth_hi(rl, 0.58))
            d_lat = s * 1.1 * side * w
        elif control == 'angle_height':
            w = max(smooth_lo(rf, 0.55), smooth_hi(rl, 0.58))
            d_z = s * 1.05 * w
        elif control == 'angle_depth':
            w = max(smooth_lo(rf, 0.55), smooth_hi(rl, 0.58))
            d_fwd = s * 1.05 * w
        elif control == 'mid_width':
            w = bell(rf, 0.55, 0.30)
            d_lat = s * 1.1 * side * w
        elif control == 'mid_height':
            w = bell(rf, 0.55, 0.30)
            d_z = s * 1.05 * w
        elif control == 'lower_taper':
            w = smooth_lo(rz, 0.55)
            d_lat = s * 1.1 * side * w
        else:
            d_lat = s * 0.8 * side
        return d_lat, d_fwd, d_z

    # --- CHIN ---
    if region == 'chin':
        if control in ('height', 'chin_height'):
            d_z = s * 1.0
        elif control == 'width':
            d_lat = s * 0.95 * side * (0.2 + 0.8 * rl)
        elif control == 'depth':
            d_fwd = s * 1.0
        elif control == 'tip_length':
            # Positive = longer chin downward
            w = smooth_lo(rz, 0.55) * (1.0 - 0.35 * rl)
            d_z = -s * 1.15 * w
        elif control == 'tip_depth':
            w = smooth_hi(rf, 0.42) * (1.0 - 0.35 * rl)
            d_fwd = s * 1.15 * w
        elif control == 'tip_width':
            w = smooth_lo(rz, 0.65)
            d_lat = s * 1.05 * side * w
        elif control == 'under_depth':
            w = smooth_lo(rz, 0.48)
            d_fwd = s * 1.05 * w
        else:
            d_z = s * 0.8
        return d_lat, d_fwd, d_z

    return 0.0, 0.0, 0.0


class CoalescingJobQueue:
    """Thread-safe FIFO job queue with latest-wins coalescing for rapid draft drags."""

    def __init__(self):
        self._lock = threading.Lock()
        self._dq = collections.deque()

    def put(self, fn_gen, done, box, coalesce_key=None, superseded_data_fn=None):
        superseded = []
        with self._lock:
            if coalesce_key is not None:
                kept = collections.deque()
                for item in self._dq:
                    if item[0] == coalesce_key:
                        superseded.append(item)
                    else:
                        kept.append(item)
                self._dq = kept
            self._dq.append((coalesce_key, fn_gen, done, box))
        for _k, _fn, old_done, old_box in superseded:
            old_box['ok'] = True
            old_box['data'] = superseded_data_fn() if superseded_data_fn else {'coalesced': True}
            old_done.set()

    def get_nowait(self):
        with self._lock:
            if not self._dq:
                return None
            return self._dq.popleft()

    def empty(self):
        with self._lock:
            return len(self._dq) == 0


class StudioEngine:
    """Owns the active MetaHuman character, live preview stage, dual-RT capture, decals, and Undo/Redo."""

    def __init__(self):
        self.ready = False
        self.boot_stage = 'Starting Unreal Engine 5.9...'
        self.boot_progress = 10
        self.loading_stage = 'Starting Unreal Engine 5.9...'
        self.loading_pct = 10
        self.ch = None
        self.char_name = None
        self.char_path = None
        self.base_preset = 'Vivian'
        self.actor = None
        self.light_actors = {'key': None, 'fill': None, 'rim': None, 'sky': None}
        self.light_cfg = {
            'preset': 'studio',
            'key_yaw': 38.0,
            'key_pitch': 28.0,
            'key_intensity': 9.5,
            'key_warmth': 0.0,
            'fill_intensity': 2.8,
            'rim_intensity': 7.5,
        }
        self.cap = None
        self.rt_draft = None
        self.rt_hq = None
        self.rt_photo_draft = None
        self.rt_photo_hq = None
        self.rt = None
        env_q = os.environ.get('MHFS_DEFAULT_QUALITY', 'balanced').strip().lower()
        default_preset = env_q if env_q in GRAPHICS_PRESETS else 'balanced'
        self.graphics_settings = self._load_graphics_settings(default_preset)
        self.quality = self._derive_quality_key(self.graphics_settings)
        self.eyes_pos = unreal.Vector(0, 0, 160)
        self.fwd = unreal.Vector(0, 1, 0)
        self.side = unreal.Vector(-1, 0, 0)
        self.left_axis = unreal.Vector(-1, 0, 0)
        self.cam = {'yaw': 0.0, 'pitch': -2.0, 'dist': 88.0, 'target_z': -3.5, 'lens_mm': 85.0, 'lighting': 'studio'}
        self.latest_png = b''
        self.latest_mime = 'image/jpeg'
        self.starter_png = b''
        self.starter_mime = 'image/jpeg'
        self._logged_jpg_fallback = False
        self.frame_seq = 0
        self.hq_seq = 0
        self.styling_hair = False
        self.preset_coeff_cache = {}
        self.sculpt_values = {}
        self.sculpt_eff = {}
        self.sculpt_regions = {}
        self.landmark_axes = {'lat_idx': 0, 'fwd_idx': 1, 'fwd_sign': 1.0, 'cx': 0.0}
        self.projected_hotspots = {}
        self.projected_points = []
        self.blend_weights = {}
        self.grooms_catalog = None
        self.selected_grooms = {}
        self.outfit_mode = 'clothed'
        self.outfit_style = dict(DEFAULT_OUTFIT_STYLE)
        self._logged_outfit_params = False
        self.saved_outfit_key = None
        self.body_unlock_ranges = False
        self.bust_simple = {'size': 0.0, 'lift': 0.0, 'spacing': 0.0, 'band': 0.0}
        self.fantasy_tint = {'enabled': False, 'color': '#ffffff', 'intensity': 0.65}
        self.limbal_preset = 'natural'
        self.current_emote = 'neutral'
        self.emote_pos = 0.0
        self._emote_cache = {}
        self._pose_cache = {}
        self._face_orig_anim_mode = None
        self._face_pp_cls = None
        self._active_emote_curves = set()
        self._saved_jaw_open = None
        self.overlays = []
        self.overlay_actors = {}
        self.overlay_mids = {}
        self._overlay_cache = {}
        self._overlay_png_hashes = {}
        self.overlay_base_mat = None
        self.undo_stack = []
        self.redo_stack = []
        self.starter_snapshot = None
        self._drag_undo_key = None
        self._last_state_cache = {'loaded': False}
        self.dirty = False
        self._refine_times = []
        self._current_max_fps = None

        # Studio Photo Mode state
        self.photo_mode = False
        self.photo_aspect = '16:9'
        self.photo_cam = {
            'pos': [0.0, 145.0, 132.0],
            'target': [0.0, 0.0, 132.0],
            'yaw': 0.0,
            'pitch': -2.0,
            'roll': 0.0,
            'fov': 32.0,
            'dof_enabled': False,
            'dof_fstop': 2.8,
            'dof_focus': 145.0,
            'dof_auto_focus': True,
            'preset': 'waist_up',
        }
        self.photo_backdrop = {
            'preset': 'dark_studio',
            'custom_color': '#262b38',
            'glow': 0.28,
            'floor_gloss': 0.25,
        }
        self.photo_filter = dict(PHOTO_FILTERS['natural'])
        self.photo_filter['preset'] = 'natural'
        self.photo_lighting = dict(PHOTO_LIGHT_PRESETS['studio'])
        self.photo_lighting['preset'] = 'studio'
        self.photo_cast = []
        self._photo_costar_handles = {}
        self._photo_drivers = {}
        self._skinned_outfit_ids = set()
        self._ik_retargeter = None
        self._skm_body_template = None
        self._body_pp_cls = None
        self._photo_stage_actors = {'dome': None, 'floor': None, 'glow': None}
        self._photo_stage_mids = {'dome_plane': None, 'floor_plane': None, 'dome_glow': None, 'floor_glow': None, 'back_glow': None}
        self._photo_saved_light_cfg = None
        self._photo_saved_emote = 'neutral'
        self._photo_saved_emote_pos = 0.0
        self._photo_saved_outfit_mode = 'clothed'
        self._photo_saved_outfit_style = dict(DEFAULT_OUTFIT_STYLE)

    def _default_graphics_dict(self, preset_name='balanced'):
        p = preset_name if preset_name in GRAPHICS_PRESETS else 'balanced'
        d = dict(GRAPHICS_PRESETS[p])
        d['preset'] = p
        d['photo_resolution'] = '1080p'
        return d

    def _detect_graphics_preset(self, gs):
        compare_keys = (
            'lumen_gi', 'lumen_reflections', 'ray_tracing', 'virtual_shadows',
            'hair_strands', 'ambient_occlusion', 'bloom', 'anti_aliasing', 'render_scale',
        )
        for pname, pvals in GRAPHICS_PRESETS.items():
            if all(gs.get(k) == pvals[k] for k in compare_keys):
                return pname
        return 'custom'

    def _derive_quality_key(self, gs):
        p = gs.get('preset', 'balanced')
        if p in QUALITY_PROFILES:
            return p
        if gs.get('lumen_gi') or gs.get('render_scale') == 'ultra':
            return 'cinematic'
        if gs.get('render_scale') == 'sharp' or gs.get('virtual_shadows'):
            return 'high'
        if not gs.get('hair_strands', True):
            return 'ultra_light'
        return 'balanced'

    def _load_graphics_settings(self, default_preset='balanced'):
        gs = self._default_graphics_dict(default_preset)
        if os.path.exists(GRAPHICS_SETTINGS_FILE):
            try:
                raw = json.load(open(GRAPHICS_SETTINGS_FILE, encoding='utf-8'))
                if isinstance(raw, dict):
                    if raw.get('preset') in GRAPHICS_PRESETS:
                        gs.update(GRAPHICS_PRESETS[raw['preset']])
                    for bk in (
                        'lumen_gi', 'lumen_reflections', 'ray_tracing', 'virtual_shadows',
                        'hair_strands', 'ambient_occlusion', 'bloom', 'anti_aliasing',
                    ):
                        if bk in raw:
                            gs[bk] = bool(raw[bk])
                    if raw.get('render_scale') in ('standard', 'sharp', 'ultra'):
                        gs['render_scale'] = raw['render_scale']
                    if raw.get('photo_resolution') in ('1080p', '1440p', '4k'):
                        gs['photo_resolution'] = raw['photo_resolution']
                    gs['preset'] = self._detect_graphics_preset(gs)
            except Exception as exc:
                _log(f'Graphics settings load note: {exc}')
        return gs

    def _save_graphics_settings(self):
        try:
            with open(GRAPHICS_SETTINGS_FILE, 'w', encoding='utf-8') as fh:
                json.dump(self.graphics_settings, fh, indent=2)
        except Exception as exc:
            _log(f'Graphics settings save note: {exc}')

    def _current_gender(self):
        return PRESET_GENDER.get(self.base_preset, 'female')

    def read_slim_draft_state(self):
        """Lightweight draft response avoiding full read_state() and Photos/ directory scans during drags."""
        return {
            'ok': True,
            'loaded': bool(self.ch),
            'draft': True,
            'slim': True,
            'frame_seq': self.frame_seq,
            'hq_seq': self.hq_seq,
            'cam': dict(self.cam),
            'photo_cam': copy.deepcopy(self.photo_cam),
            'can_undo': len(self.undo_stack) > 0,
            'can_redo': len(self.redo_stack) > 0,
            'dirty': self.dirty,
        }

    def _effective_lod_pair(self):
        prof = QUALITY_PROFILES.get(self.quality, QUALITY_PROFILES['balanced'])
        return int(prof.get('forced_lod_draft', 2)), int(prof.get('forced_lod_hq', 1))

    def _effective_edit_rt_sizes(self):
        rs = self.graphics_settings.get('render_scale', 'standard')
        if rs == 'ultra':
            return (448, 560), (960, 1200)
        if rs == 'sharp':
            return (384, 480), (768, 960)
        if not self.graphics_settings.get('hair_strands', True):
            return (288, 360), (576, 720)
        return (320, 400), (640, 800)

    def _effective_photo_rt_sizes(self, aspect=None):
        ar_key = aspect if aspect in PHOTO_ASPECT_RATIOS else self.photo_aspect
        ar = PHOTO_ASPECT_RATIOS.get(ar_key, 16.0 / 9.0)
        rs = self.graphics_settings.get('render_scale', 'standard')
        hq_long = 1120 if rs == 'ultra' else (960 if rs == 'sharp' else 800)
        draft_long = 512 if rs == 'ultra' else (448 if rs == 'sharp' else 384)

        def dims(long_edge):
            if ar >= 1.0:
                w = int(long_edge)
                h = max(128, int(round(long_edge / ar)))
            else:
                h = int(long_edge)
                w = max(128, int(round(long_edge * ar)))
            # Keep dimensions even for GPU RT alignment
            w = max(128, w - (w % 2))
            h = max(128, h - (h % 2))
            return w, h

        return dims(draft_long), dims(hq_long)

    def _set_progress(self, stage, pct):
        self.boot_stage = str(stage)
        self.boot_progress = int(_clamp(pct, 0, 100))
        self.loading_stage = '' if stage == 'Ready' else str(stage)
        self.loading_pct = self.boot_progress

    def _set_max_fps(self, fps):
        if self._current_max_fps == fps:
            return
        self._current_max_fps = fps
        _exec_cmd(f't.MaxFPS {int(fps)}')

    def _create_render_targets(self):
        (dw, dh), (hw, hh) = self._effective_edit_rt_sizes()
        old_d, old_h = self.rt_draft, self.rt_hq
        new_d = unreal.RenderingLibrary.create_render_target2d(
            _world(), dw, dh, unreal.TextureRenderTargetFormat.RTF_RGBA8_SRGB
        )
        new_h = unreal.RenderingLibrary.create_render_target2d(
            _world(), hw, hh, unreal.TextureRenderTargetFormat.RTF_RGBA8_SRGB
        )
        self.rt_draft = new_d
        self.rt_hq = new_h
        self.rt = new_h
        if self.photo_mode:
            self._create_photo_render_targets()
        elif self.cap:
            self.cap.capture_component2d.set_editor_property('texture_target', new_h)
        _release_rt(old_d)
        _release_rt(old_h)

    def _create_photo_render_targets(self):
        (dw, dh), (hw, hh) = self._effective_photo_rt_sizes()
        old_pd, old_ph = self.rt_photo_draft, self.rt_photo_hq
        new_pd = unreal.RenderingLibrary.create_render_target2d(
            _world(), dw, dh, unreal.TextureRenderTargetFormat.RTF_RGBA8_SRGB
        )
        new_ph = unreal.RenderingLibrary.create_render_target2d(
            _world(), hw, hh, unreal.TextureRenderTargetFormat.RTF_RGBA8_SRGB
        )
        self.rt_photo_draft = new_pd
        self.rt_photo_hq = new_ph
        if self.cap and self.photo_mode:
            self.cap.capture_component2d.set_editor_property('texture_target', new_ph)
        _release_rt(old_pd)
        _release_rt(old_ph)

    def _all_stage_character_actors(self):
        out = []
        if self.actor is not None:
            out.append(self.actor)
        for handle in self._photo_costar_handles.values():
            a = handle.get('actor') if isinstance(handle, dict) else None
            if a is not None:
                out.append(a)
        return out

    def _apply_capture_post_process_and_flags(self):
        """Sync SceneCapture2D ShowFlags and PostProcessSettings from active graphics_settings + Photo Mode filters/DOF."""
        if not self.cap:
            return
        cc = self.cap.capture_component2d
        gs = self.graphics_settings
        aa_on = bool(gs.get('anti_aliasing', True))
        use_taa = aa_on
        try:
            flags = list(cc.get_editor_property('show_flag_settings'))
            flags = [f for f in flags if f.show_flag_name not in ('TemporalAA', 'MotionBlur', 'AntiAliasing', 'Decals')]
            for flag_name, flag_val in (
                ('AntiAliasing', aa_on),
                ('TemporalAA', use_taa),
                ('MotionBlur', False),
                ('Decals', True),
            ):
                sf = unreal.EngineShowFlagsSetting()
                sf.show_flag_name = flag_name
                sf.enabled = flag_val
                flags.append(sf)
            cc.set_editor_property('show_flag_settings', flags)
        except Exception as exc:
            _log(f'ShowFlags update note: {exc}')

        try:
            pp = cc.get_editor_property('post_process_settings')
        except Exception:
            return

        def set_pp(prop, val, override=True):
            try:
                pp.set_editor_property('override_' + prop, bool(override))
                if override:
                    pp.set_editor_property(prop, val)
            except Exception:
                pass

        # Graphics rendering method overrides (Lumen GI, Lumen Reflections, AO, Bloom)
        gi_enum = getattr(unreal, 'DynamicGlobalIlluminationMethod', None)
        if gi_enum is not None:
            set_pp(
                'dynamic_global_illumination_method',
                gi_enum.LUMEN if gs.get('lumen_gi') else gi_enum.NONE,
                True,
            )
        ref_enum = getattr(unreal, 'ReflectionMethod', None)
        if ref_enum is not None:
            set_pp(
                'reflection_method',
                ref_enum.LUMEN if gs.get('lumen_reflections') else ref_enum.NONE,
                True,
            )
        set_pp('ambient_occlusion_intensity', 0.65 if gs.get('ambient_occlusion') else 0.0, True)

        ae_enum = getattr(unreal, 'AutoExposureMethod', None)
        if ae_enum is not None:
            set_pp('auto_exposure_method', ae_enum.AEM_MANUAL, True)
        set_pp('auto_exposure_apply_physical_camera_exposure', False, True)

        if self.photo_mode:
            flt = self.photo_filter
            exp_bias = -0.25 + float(flt.get('exposure', 0.0))
            con = float(flt.get('contrast', 1.0))
            sat = float(flt.get('saturation', 1.0))
            gam = flt.get('gamma', (1.0, 1.0, 1.0))
            gain = flt.get('gain', (1.0, 1.0, 1.0))
            set_pp('auto_exposure_bias', exp_bias, True)
            set_pp('white_temp', float(flt.get('temp', 6500.0)), True)
            set_pp('white_tint', float(flt.get('tint', 0.0)), True)
            set_pp('color_saturation', _vec4(sat, sat, sat, 1.0), True)
            set_pp('color_contrast', _vec4(con, con, con, 1.0), True)
            set_pp('color_gamma', _vec4(gam[0], gam[1], gam[2], 1.0), True)
            set_pp('color_gain', _vec4(gain[0], gain[1], gain[2], 1.0), True)
            set_pp('vignette_intensity', float(flt.get('vignette', 0.14)), True)
            set_pp('bloom_intensity', float(flt.get('bloom', 0.08)) if gs.get('bloom', True) else 0.0, True)
            set_pp('film_grain_intensity', float(flt.get('grain', 0.0)), True)
            set_pp('sharpen', float(flt.get('sharpen', 0.10)), True)

            if self.photo_cam.get('dof_enabled'):
                fdist = self._compute_photo_focus_distance()
                set_pp('depth_of_field_fstop', float(_clamp(self.photo_cam.get('dof_fstop', 2.8), 1.4, 16.0)), True)
                set_pp('depth_of_field_focal_distance', float(_clamp(fdist, 20.0, 1000.0)), True)
                set_pp('depth_of_field_sensor_width', 36.0, True)
            else:
                set_pp('depth_of_field_fstop', 4.0, False)
                set_pp('depth_of_field_focal_distance', 100.0, False)
                set_pp('depth_of_field_sensor_width', 36.0, False)
        else:
            set_pp('auto_exposure_bias', -0.25, True)
            set_pp('vignette_intensity', 0.14, True)
            set_pp('bloom_intensity', 0.06 if gs.get('bloom', True) else 0.0, True)
            for reset_p in (
                'white_temp', 'white_tint', 'color_saturation', 'color_contrast',
                'color_gamma', 'color_gain', 'film_grain_intensity', 'sharpen',
                'depth_of_field_fstop', 'depth_of_field_focal_distance', 'depth_of_field_sensor_width',
            ):
                set_pp(reset_p, 0.0, False)

        try:
            cc.set_editor_property('post_process_settings', pp)
        except Exception as exc:
            _log(f'PostProcessSettings apply note: {exc}')

    def _apply_quality_cvars(self):
        gs = self.graphics_settings
        self.quality = self._derive_quality_key(gs)
        prof = QUALITY_PROFILES.get(self.quality, QUALITY_PROFILES['balanced'])
        full_strands = bool(gs.get('hair_strands', True))
        vsm = bool(gs.get('virtual_shadows'))
        q = self.quality

        # 1. Execute ALL sg.* scalability groups FIRST so subsequent r.* overrides are never clobbered!
        shadow_q = 3 if (vsm or q in ('high', 'cinematic')) else (1 if q == 'ultra_light' else 2)
        if q == 'ultra_light':
            _exec_cmd(f'sg.ShadowQuality {shadow_q}')
            _exec_cmd('sg.EffectsQuality 0')
            _exec_cmd('sg.PostProcessQuality 1')
            _exec_cmd('sg.TextureQuality 1')
            _exec_cmd('sg.ShadingQuality 1')
            _exec_cmd('sg.FoliageQuality 0')
        elif q == 'balanced':
            _exec_cmd(f'sg.ShadowQuality {shadow_q}')
            _exec_cmd('sg.EffectsQuality 1')
            _exec_cmd('sg.PostProcessQuality 2')
            _exec_cmd('sg.TextureQuality 2')
            _exec_cmd('sg.ShadingQuality 2')
            _exec_cmd('sg.FoliageQuality 0')
        elif q == 'high':
            _exec_cmd(f'sg.ShadowQuality {shadow_q}')
            _exec_cmd('sg.EffectsQuality 2')
            _exec_cmd('sg.PostProcessQuality 2')
            _exec_cmd('sg.TextureQuality 3')
            _exec_cmd('sg.ShadingQuality 3')
            _exec_cmd('sg.FoliageQuality 1')
        else:  # cinematic
            _exec_cmd(f'sg.ShadowQuality {shadow_q}')
            _exec_cmd('sg.EffectsQuality 3')
            _exec_cmd('sg.PostProcessQuality 3')
            _exec_cmd('sg.TextureQuality 3')
            _exec_cmd('sg.ShadingQuality 3')
            _exec_cmd('sg.FoliageQuality 1')

        # 2. Apply explicit r.* VRAM, laptop scalability, and HairStrands overrides AFTER sg.*
        rt_pool_map = {'ultra_light': 128, 'balanced': 200, 'high': 300, 'cinematic': 400}
        mip_bias_map = {'ultra_light': 2, 'balanced': 1, 'high': 0, 'cinematic': 0}
        _exec_cmd(f"r.RenderTargetPoolMin {rt_pool_map.get(q, 200)}")
        _exec_cmd(f"r.SceneColorFormat {3 if q in ('ultra_light', 'balanced') else 4}")
        _exec_cmd(f"r.SSS.HalfRes {1 if q in ('ultra_light', 'balanced') else 0}")
        _exec_cmd(f"r.Streaming.MipBias {mip_bias_map.get(q, 1)}")
        _exec_cmd(f"r.Streaming.PoolSize {prof['pool_size']}")

        _exec_cmd('r.HairStrands.Simulation 0')
        _exec_cmd('r.HairStrands.SwapType 0')
        _exec_cmd('r.HairStrands.Strands 1')
        _exec_cmd('r.HairStrands.ManualSkinCache 1')
        _exec_cmd(f"r.HairStrands.Visibility.MSAA.SamplePerPixel {prof['hair_msaa']}")
        _exec_cmd('r.HairStrands.Strands.BulkData.ReleaseAfterUse 0')
        _exec_cmd(f"r.HairStrands.DeepShadow {0 if q == 'ultra_light' else 1}")
        _exec_cmd(f"r.HairStrands.Voxelization {1 if full_strands else 0}")
        _exec_cmd(f"r.HairStrands.LOD.Bias {0 if full_strands else 2}")
        _exec_cmd(f"r.HairStrands.Strands.ScreenSizeScale {1.0 if full_strands else 0.65}")

        _exec_cmd(f"r.DynamicGlobalIlluminationMethod {1 if gs.get('lumen_gi') else 0}")
        _exec_cmd(f"r.ReflectionMethod {1 if gs.get('lumen_reflections') else 0}")
        _exec_cmd(f"r.Shadow.Virtual.Enable {1 if vsm else 0}")
        _exec_cmd(f"r.Shadow.MaxResolution {2048 if vsm else 1024}")
        _exec_cmd(f"r.AmbientOcclusionLevels {2 if gs.get('ambient_occlusion') else 0}")
        _exec_cmd(f"r.DefaultFeature.Bloom {1 if gs.get('bloom', True) else 0}")
        if not gs.get('anti_aliasing', True):
            _exec_cmd('r.AntiAliasingMethod 0')
        else:
            # Always use TAA (2) when AA is enabled so Hair Strands render smoothly
            _exec_cmd('r.AntiAliasingMethod 2')

        self._sync_light_shadow_flags()
        for act in self._all_stage_character_actors():
            _apply_groom_card_mode(act, False)
        self._apply_capture_post_process_and_flags()

    def _all_grooms_ready(self):
        """Return True when every active GroomComponent with a groom_asset also has a ready binding_asset."""
        actors = self._all_stage_character_actors()
        if not actors:
            return True
        any_groom = False
        for act in actors:
            try:
                grooms = list(act.get_components_by_class(unreal.GroomComponent))
            except Exception:
                continue
            for g in grooms:
                if g is None:
                    continue
                try:
                    ga = g.get_editor_property('groom_asset')
                    if ga is not None:
                        any_groom = True
                        if g.get_editor_property('binding_asset') is None:
                            return False
                except Exception:
                    pass
        return any_groom or True

    def _ensure_grooms_applied(self, force_dirty=False):
        """Ensure every GroomComponent across main + Photo Mode co-stars matches hair_strands setting."""
        actors = self._all_stage_character_actors()
        if not actors:
            return False
        use_cards = not bool(self.graphics_settings.get('hair_strands', True))
        has_bound = False
        for act in actors:
            _apply_groom_card_mode(act, use_cards, force_dirty=force_dirty)
            try:
                grooms = list(act.get_components_by_class(unreal.GroomComponent))
            except Exception:
                continue
            for g in grooms:
                if g is None:
                    continue
                try:
                    if g.get_editor_property('groom_asset') is not None and g.get_editor_property('binding_asset') is not None:
                        has_bound = True
                except Exception:
                    pass
        return has_bound

    def _sync_face_body_seam(self):
        """Re-sync face/body skeletal animation pose after body/outfit/assembly edits (eliminates collarbone gap)."""
        face, body = self._get_mesh_components()
        if body is not None:
            try:
                bmode = body.get_animation_mode()
                body.override_animation_data(None, is_looping=False, is_playing=False, position=0.0)
                target_bmode = (
                    bmode if bmode != unreal.AnimationMode.ANIMATION_SINGLE_NODE
                    else unreal.AnimationMode.ANIMATION_BLUEPRINT
                )
                body.set_animation_mode(target_bmode)
            except Exception as exc:
                _log(f'Body seam sync note: {exc}')
        if face is not None:
            try:
                face.override_animation_data(None, is_looping=False, is_playing=False, position=0.0)
                face.set_animation_mode(unreal.AnimationMode.ANIMATION_BLUEPRINT)
            except Exception as exc:
                _log(f'Face seam sync note: {exc}')
            if self.current_emote != 'neutral':
                try:
                    self._apply_emote_curves_sync(face, self.current_emote, pos_norm=self.emote_pos)
                except Exception as exc:
                    _log(f'Emote re-apply after seam sync note: {exc}')

    def _apply_fantasy_skin_tint(self):
        """Apply full-body fantasy skin tint across ALL face and body skin MIDs via 'Basecolor Global Multiply'."""
        if not self.actor:
            return
        ft = self.fantasy_tint or {}
        enabled = bool(ft.get('enabled', False))
        color_hex = str(ft.get('color') or '#ffffff').strip()
        intensity = _clamp(ft.get('intensity', 0.65), 0.0, 1.0)

        if (not enabled) or intensity <= 0.001 or color_hex.lower() in ('#ffffff', '#fff'):
            lc = unreal.LinearColor(1.0, 1.0, 1.0, 1.0)
        else:
            target = _linear_from_hex(color_hex)
            mr = _clamp(max(0.02, float(target.r)) / 0.45, 0.04, 2.4)
            mg = _clamp(max(0.02, float(target.g)) / 0.25, 0.04, 2.4)
            mb = _clamp(max(0.02, float(target.b)) / 0.16, 0.04, 2.4)
            lc = unreal.LinearColor(mr ** intensity, mg ** intensity, mb ** intensity, 1.0)

        face, body = self._get_mesh_components()
        for comp in (face, body):
            if comp is None:
                continue
            try:
                n_mats = comp.get_num_materials()
            except Exception:
                continue
            for mi in range(n_mats):
                try:
                    mid = comp.get_material(mi)
                    if mid is None or not hasattr(mid, 'set_vector_parameter_value'):
                        continue
                    mname = str(mid.get_name()).lower()
                    if 'skin' not in mname:
                        continue
                    mid.set_vector_parameter_value('Basecolor Global Multiply', lc)
                except Exception:
                    pass

    def _post_assembly_sync(self, force_groom_dirty=False, sync_seam=True):
        """Restore seam alignment, groom card mode, full-body skin tint, outfit tint, and underwear mask."""
        if sync_seam:
            self._sync_face_body_seam()
        self._ensure_grooms_applied(force_dirty=force_groom_dirty)
        self._apply_fantasy_skin_tint()
        if self.outfit_mode == 'underwear':
            self._clear_body_hide_mask()
        else:
            self._apply_outfit_style_sync(self.outfit_style, actor=self.actor)

    def _reinit_grooms_gen(self, actors=None):
        """Briefly pulse Editor viewport realtime (8 ticks) so UE 5.9 runs HairStrands ProcessLODSelection."""
        targets = actors if actors is not None else self._all_stage_character_actors()
        if not targets:
            return
        want = not bool(self.graphics_settings.get('hair_strands', True))
        for act in targets:
            _apply_groom_card_mode(act, want, force_dirty=True)
        les = None
        try:
            les = unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)
            if les is not None:
                les.editor_set_viewport_realtime(True)
                if hasattr(les, 'editor_invalidate_viewports'):
                    les.editor_invalidate_viewports()
        except Exception:
            les = None
        try:
            for _ in range(8):
                yield
        finally:
            if les is not None:
                try:
                    les.editor_set_viewport_realtime(False)
                except Exception:
                    pass
        yield
        yield

    def init_stage(self):
        self._set_progress('Configuring studio performance...', 30)
        try:
            les = unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)
            if les is not None:
                les.editor_set_viewport_realtime(False)
        except Exception as exc:
            _log(f'Viewport realtime disable note: {exc}')

        self._apply_quality_cvars()
        self._set_max_fps(60)

        self._set_progress('Initializing capture camera...', 55)
        self._clear_lights()
        self._create_render_targets()
        self.cap = _eas().spawn_actor_from_class(
            unreal.SceneCapture2D, unreal.Vector(0, 0, 0), unreal.Rotator(0, 0, 0)
        )
        cc = self.cap.capture_component2d
        cc.set_editor_property('texture_target', self.rt_hq)
        cc.set_editor_property('capture_source', unreal.SceneCaptureSource.SCS_FINAL_COLOR_LDR)
        cc.set_editor_property('capture_every_frame', False)
        cc.set_editor_property('capture_on_movement', False)
        cc.set_editor_property('always_persist_rendering_state', True)
        self._apply_capture_post_process_and_flags()

        self._set_progress('Scanning hair & grooming catalog...', 80)
        self._scan_grooms()
        self._get_overlay_base_material()
        self.ready = True
        self._set_progress('Ready', 100)
        _log(f'Studio stage initialized (quality={self.quality}).')

    def _scan_grooms(self):
        eal = _eal()
        out = {}
        for slot, folder in GROOM_FOLDERS.items():
            path = f'{GROOMS_ROOT}{folder}'
            items = []
            try:
                assets = eal.list_assets(path, recursive=False)
                for a in sorted(assets):
                    short = a.split('/')[-1].split('.')[0]
                    if short.startswith('WI_'):
                        items.append({
                            'id': short,
                            'label': _friendly_groom_name(short),
                            'thumb': f'/thumbs/grooms/{slot}/{short}.jpg',
                        })
            except Exception as exc:
                _log(f'Groom scan skip {slot}: {exc}')
            out[slot] = items
        self.grooms_catalog = out

    # ---------------- Studio Light Rig (In-Place Updates, Zero Respawn) ----------------

    def _clear_lights(self):
        for k, a in list(self.light_actors.items()):
            if a is not None:
                try:
                    _eas().destroy_actor(a)
                except Exception:
                    pass
            self.light_actors[k] = None

    def _spawn_rect(self, name, pos, aim, cd, w, h, color=(1.0, 1.0, 1.0), cast_shadows=False):
        rot = unreal.MathLibrary.find_look_at_rotation(pos, aim)
        a = _eas().spawn_actor_from_class(unreal.RectLight, pos, rot)
        a.set_actor_label(name)
        lc = a.light_component
        lc.set_editor_property('intensity_units', unreal.LightUnits.CANDELAS)
        lc.set_editor_property('intensity', float(cd))
        lc.set_editor_property('source_width', float(w))
        lc.set_editor_property('source_height', float(h))
        lc.set_editor_property(
            'light_color',
            unreal.Color(int(color[0] * 255), int(color[1] * 255), int(color[2] * 255), 255),
        )
        lc.set_editor_property('attenuation_radius', 1500.0)
        lc.set_editor_property('mobility', unreal.ComponentMobility.MOVABLE)
        try:
            lc.set_editor_property('cast_shadows', bool(cast_shadows))
        except Exception:
            pass
        return a

    def _sync_light_shadow_flags(self):
        """Keep Key + Rim shadows active in balanced/high/cinematic (disable Fill shadows; disable Rim shadows in ultra_light only)."""
        rim_shadows = self.quality in ('balanced', 'high', 'cinematic')
        for k, want in (('key', True), ('fill', False), ('rim', rim_shadows)):
            a = self.light_actors.get(k)
            if a is None:
                continue
            try:
                a.light_component.set_editor_property('cast_shadows', want)
            except Exception:
                pass

    def _ensure_lights(self):
        t = self.eyes_pos - unreal.Vector(0, 0, 4)
        rim_shadows = self.quality in ('balanced', 'high', 'cinematic')
        if self.light_actors['key'] is None:
            self.light_actors['key'] = self._spawn_rect('key', t + self.fwd * 120, t, 9.5, 90, 90, cast_shadows=True)
        if self.light_actors['fill'] is None:
            self.light_actors['fill'] = self._spawn_rect('fill', t + self.fwd * 120 - self.side * 100, t, 2.8, 125, 125, cast_shadows=False)
        if self.light_actors['rim'] is None:
            self.light_actors['rim'] = self._spawn_rect('rim', t - self.fwd * 90 + unreal.Vector(0, 0, 75), t, 7.5, 55, 55, cast_shadows=rim_shadows)
        if self.light_actors['sky'] is None:
            sky = _eas().spawn_actor_from_class(unreal.SkyLight, unreal.Vector(0, 0, 300), unreal.Rotator(0, 0, 0))
            sky.set_actor_label('studio_sky')
            sky.light_component.set_editor_property('intensity', 0.14)
            sky.light_component.set_editor_property('mobility', unreal.ComponentMobility.MOVABLE)
            self.light_actors['sky'] = sky
        self._sync_light_shadow_flags()

    def _update_rect_inplace(self, actor, pos, aim, intensity, size_wh, rgb):
        rot = unreal.MathLibrary.find_look_at_rotation(pos, aim)
        actor.set_actor_location_and_rotation(pos, rot, False, True)
        lc = actor.light_component
        lc.set_editor_property('intensity', float(max(0.0, intensity)))
        lc.set_editor_property('source_width', float(size_wh))
        lc.set_editor_property('source_height', float(size_wh))
        lc.set_editor_property(
            'light_color',
            unreal.Color(
                int(_clamp(rgb[0], 0.0, 1.0) * 255),
                int(_clamp(rgb[1], 0.0, 1.0) * 255),
                int(_clamp(rgb[2], 0.0, 1.0) * 255),
                255,
            ),
        )

    def _apply_lights_inplace(self):
        self._ensure_lights()
        t = self.eyes_pos - unreal.Vector(0, 0, 4)
        f, s = self.fwd, self.side
        up = unreal.Vector(0, 0, 1)
        pmeta = LIGHT_PRESETS.get(self.light_cfg.get('preset', 'studio'), LIGHT_PRESETS['studio'])

        yaw_r = math.radians(float(self.light_cfg['key_yaw']))
        pitch_r = math.radians(float(self.light_cfg['key_pitch']))
        key_dist = 155.0
        horiz = f * math.cos(yaw_r) + s * math.sin(yaw_r)
        key_dir = (horiz * math.cos(pitch_r) + up * math.sin(pitch_r)).normal()
        key_pos = t + key_dir * key_dist
        key_rgb = _warmth_to_rgb(float(self.light_cfg['key_warmth']))

        # Fill opposes key laterally for balanced portrait modeling
        fill_yaw = yaw_r - math.radians(82.0 if self.light_cfg['key_yaw'] >= 0 else -82.0)
        fill_dir = (f * math.cos(fill_yaw) + s * math.sin(fill_yaw) + up * 0.12).normal()
        fill_pos = t + fill_dir * 160.0
        fill_rgb = (0.92, 0.96, 1.0) if self.light_cfg['key_warmth'] >= 0 else (1.0, 0.97, 0.94)

        # Rim sits behind and above opposite key
        rim_yaw = yaw_r + math.radians(150.0)
        rim_dir = (f * math.cos(rim_yaw) + s * math.sin(rim_yaw) + up * 0.62).normal()
        rim_pos = t + rim_dir * 135.0
        rim_rgb = (0.96, 0.98, 1.0)

        self._update_rect_inplace(
            self.light_actors['key'], key_pos, t,
            float(self.light_cfg['key_intensity']), pmeta['key_size'], key_rgb
        )
        self._update_rect_inplace(
            self.light_actors['fill'], fill_pos, t,
            float(self.light_cfg['fill_intensity']), pmeta['fill_size'], fill_rgb
        )
        rim_mult = 0.55 if self.quality == 'ultra_light' else 1.0
        self._update_rect_inplace(
            self.light_actors['rim'], rim_pos, t,
            float(self.light_cfg['rim_intensity']) * rim_mult, pmeta['rim_size'], rim_rgb
        )
        if self.light_actors['sky'] is not None:
            self.light_actors['sky'].light_component.set_editor_property('intensity', float(pmeta['sky_intensity']))

    def _setup_lights(self, preset='studio'):
        key = preset if preset in LIGHT_PRESETS else 'studio'
        p = LIGHT_PRESETS[key]
        self.light_cfg = {
            'preset': 'flat' if key == 'soft' else key,
            'key_yaw': p['key_yaw'],
            'key_pitch': p['key_pitch'],
            'key_intensity': p['key_intensity'],
            'key_warmth': p['key_warmth'],
            'fill_intensity': p['fill_intensity'],
            'rim_intensity': p['rim_intensity'],
        }
        self.cam['lighting'] = self.light_cfg['preset']
        self._apply_lights_inplace()

    def apply_lights_gen(self, body):
        draft = bool(body.get('draft', False))
        if body.get('reset'):
            self._setup_lights('studio')
        else:
            if 'preset' in body and body['preset'] in LIGHT_PRESETS:
                self._setup_lights(body['preset'])
            if 'key_yaw' in body:
                self.light_cfg['key_yaw'] = _clamp(body['key_yaw'], -180.0, 180.0)
            if 'key_pitch' in body:
                self.light_cfg['key_pitch'] = _clamp(body['key_pitch'], -30.0, 75.0)
            if 'key_intensity' in body:
                self.light_cfg['key_intensity'] = _clamp(body['key_intensity'], 0.0, 25.0)
            if 'key_warmth' in body:
                self.light_cfg['key_warmth'] = _clamp(body['key_warmth'], -1.0, 1.0)
            if 'fill_intensity' in body:
                self.light_cfg['fill_intensity'] = _clamp(body['fill_intensity'], 0.0, 15.0)
            if 'rim_intensity' in body:
                self.light_cfg['rim_intensity'] = _clamp(body['rim_intensity'], 0.0, 20.0)
            self._apply_lights_inplace()
        yield from self.capture_frame_now(warmup_ticks=1 if draft else 3, draft=draft)

    # ---------------- Character Skeleton / Camera / Landmarks ----------------

    def _get_mesh_components(self):
        if not self.actor:
            return None, None
        comps = list(self.actor.get_components_by_class(unreal.SkeletalMeshComponent))
        face = next((c for c in comps if c.get_name().lower().startswith('face')), None)
        body = next((c for c in comps if c.get_name().lower().startswith('body')), None)
        return face, body

    def _update_face_frame(self):
        face, body = self._get_mesh_components()
        if not face:
            return
        _lod_d, lod_hq = self._effective_lod_pair()
        want_lod = 0 if self.photo_mode else lod_hq
        try:
            if self.quality in ('high', 'cinematic'):
                face.prestream_textures(120.0, True, 0)
            face.set_forced_lod(want_lod)
            face.set_editor_property('receives_decals', True)
        except Exception:
            pass
        if body:
            try:
                body.set_editor_property('receives_decals', True)
            except Exception:
                pass
        for lod in self.actor.get_components_by_class(unreal.LODSyncComponent):
            try:
                lod.set_editor_property('forced_lod', 0)
            except Exception:
                pass
        le = face.get_socket_location('FACIAL_L_Eye')
        re_ = face.get_socket_location('FACIAL_R_Eye')
        head = face.get_socket_location('head')
        self.eyes_pos = (le + re_) * 0.5
        fwd = self.eyes_pos - head
        fwd.z = 0.0
        self.fwd = fwd.normal() if fwd.length() > 1e-4 else unreal.Vector(0, 1, 0)
        self.side = unreal.Vector(-self.fwd.y, self.fwd.x, 0.0)
        lvec = le - re_
        lvec.z = 0.0
        self.left_axis = lvec.normal() if lvec.length() > 1e-4 else self.side

    def _sync_overlay_shader_params(self, cam_pos, cam_rot, light_cfg=None):
        """Sync live BoxCenter/BoxAxes and CamPos/CamFwd/KeyLightDir for all 3D overlay decals (Edit + Photo Mode)."""
        if not self.overlay_mids:
            return
        lcfg = light_cfg if isinstance(light_cfg, dict) else (self.photo_lighting if self.photo_mode else self.light_cfg)
        cfwd = unreal.MathLibrary.get_forward_vector(cam_rot)
        yaw_l = math.radians(float(lcfg.get('key_yaw', 38.0)))
        pit_l = math.radians(float(lcfg.get('key_pitch', 28.0)))
        kdir = ((self.fwd * math.cos(yaw_l) + self.side * math.sin(yaw_l)) * math.cos(pit_l)
                + unreal.Vector(0, 0, math.sin(pit_l))).normal()
        lc_cpos = unreal.LinearColor(cam_pos.x, cam_pos.y, cam_pos.z, 1.0)
        lc_cfwd = unreal.LinearColor(cfwd.x, cfwd.y, cfwd.z, 1.0)
        lc_ldir = unreal.LinearColor(kdir.x, kdir.y, kdir.z, 1.0)
        for oid, mid in list(self.overlay_mids.items()):
            try:
                mid.set_vector_parameter_value('CamPos', lc_cpos)
                mid.set_vector_parameter_value('CamFwd', lc_cfwd)
                mid.set_vector_parameter_value('KeyLightDir', lc_ldir)
                ov_actor = self.overlay_actors.get(oid)
                if ov_actor is not None:
                    loc = ov_actor.get_actor_location()
                    arot = ov_actor.get_actor_rotation()
                    bfwd = unreal.MathLibrary.get_forward_vector(arot)
                    brgt = unreal.MathLibrary.get_right_vector(arot)
                    bup = unreal.MathLibrary.get_up_vector(arot)
                    mid.set_vector_parameter_value('BoxCenter', unreal.LinearColor(loc.x, loc.y, loc.z, 1.0))
                    mid.set_vector_parameter_value('BoxFwd', unreal.LinearColor(bfwd.x, bfwd.y, bfwd.z, 1.0))
                    mid.set_vector_parameter_value('BoxRight', unreal.LinearColor(brgt.x, brgt.y, brgt.z, 1.0))
                    mid.set_vector_parameter_value('BoxUp', unreal.LinearColor(bup.x, bup.y, bup.z, 1.0))
            except Exception:
                pass

    def _position_camera(self, compute_landmarks=True):
        t = self.eyes_pos + unreal.Vector(0, 0, float(self.cam['target_z']))
        yaw = math.radians(float(self.cam['yaw']))
        pitch = math.radians(float(self.cam['pitch']))
        dist = float(self.cam['dist'])
        horiz = self.fwd * math.cos(yaw) + self.side * math.sin(yaw)
        d = (horiz * math.cos(pitch) + unreal.Vector(0, 0, math.sin(pitch))).normal()
        pos = t + d * dist
        rot = unreal.MathLibrary.find_look_at_rotation(pos, t)
        self.cap.set_actor_location_and_rotation(pos, rot, False, True)
        lens_mm = float(self.cam['lens_mm'])
        fov = math.degrees(2.0 * math.atan(12.0 / max(18.0, lens_mm)))
        cc = self.cap.capture_component2d
        cc.set_editor_property('fov_angle', fov)
        cc.set_editor_property('camera_cut_this_frame', True)
        self._sync_overlay_shader_params(pos, rot, self.light_cfg)
        if compute_landmarks:
            self._compute_projected_landmarks(pos, rot, fov)

    def _classify_landmarks(self):
        """Partition all MetaHuman 3D landmarks into 8 anatomical regions including ears."""
        if not self.ch or not self.actor:
            return
        lms = list(_sub().get_face_landmarks(self.ch))
        if not lms:
            return
        xs = [p.x for p in lms]
        ys = [p.y for p in lms]
        cx = 0.5 * (min(xs) + max(xs))
        cy = 0.5 * (min(ys) + max(ys))
        sym_x = sum(min(abs((p.x - cx) + (q.x - cx)) + abs(p.z - q.z) for q in lms) for p in lms)
        sym_y = sum(min(abs((p.y - cy) + (q.y - cy)) + abs(p.z - q.z) for q in lms) for p in lms)
        if sym_x <= sym_y:
            lat_idx, fwd_idx = 0, 1
            fwd_sign = 1.0 if max(ys) - cy >= cy - min(ys) else -1.0
        else:
            lat_idx, fwd_idx = 1, 0
            fwd_sign = 1.0 if max(xs) - cx >= cx - min(xs) else -1.0

        self.landmark_axes = {
            'lat_idx': lat_idx,
            'fwd_idx': fwd_idx,
            'fwd_sign': fwd_sign,
            'cx': cx if lat_idx == 0 else cy,
        }

        xf = self.actor.get_actor_transform()
        regions = {
            'ears': [], 'brows': [], 'eyes': [], 'nose': [],
            'cheeks': [], 'lips': [], 'jaw': [], 'chin': [],
        }
        all_entries = []
        for i, p in enumerate(lms):
            wp = xf.transform_location(p) if abs(p.z - self.eyes_pos.z) > 40 else p
            rel = wp - self.eyes_pos
            dz = float(rel.z)
            d_lat = float(rel.dot(self.side))
            d_fwd = float(rel.dot(self.fwd))
            d_left = float(rel.dot(self.left_axis))
            alat_cm = abs(d_lat)
            lat_local = (p.x if lat_idx == 0 else p.y) - self.landmark_axes['cx']
            side = 1 if lat_local >= 0 else -1
            zn = _clamp((dz + 14.0) / 22.0, 0.0, 1.0)
            alat = min(1.0, alat_cm / 8.5)
            entry = {
                'i': i, 'side': side, 'dz': dz, 'alat_cm': alat_cm, 'd_fwd': d_fwd,
                'd_left': d_left, 'is_left': d_left >= 0.0, 'zn': zn, 'alat': alat,
            }
            all_entries.append(entry)

            # Classify ear landmarks FIRST before filtering rear-of-head landmarks
            if alat_cm >= 6.4 and -6.8 <= dz <= 3.2 and -14.5 <= d_fwd <= -1.2:
                regions['ears'].append(entry)
                continue

            # Skip neck & rear-of-skull landmarks
            if dz < -13.2 or d_fwd < -7.5:
                continue

            if 1.1 <= dz <= 4.8 and alat_cm <= 6.6 and d_fwd >= -3.8:
                regions['brows'].append(entry)
            elif -1.4 <= dz < 1.2 and 1.1 <= alat_cm <= 5.8 and d_fwd >= -3.2:
                regions['eyes'].append(entry)
            elif -4.8 <= dz <= 0.9 and alat_cm <= 2.4 and d_fwd >= -0.8:
                regions['nose'].append(entry)
            elif -5.8 <= dz < -0.5 and 2.3 < alat_cm <= 6.8 and d_fwd >= -4.2:
                regions['cheeks'].append(entry)
            elif -8.6 <= dz < -4.6 and alat_cm <= 3.7 and d_fwd >= -2.6:
                regions['lips'].append(entry)
            elif -12.8 <= dz < -8.4 and alat_cm <= 3.5 and d_fwd >= -4.5:
                regions['chin'].append(entry)
            elif -12.6 <= dz < -5.2 and 2.6 < alat_cm <= 7.5 and d_fwd >= -7.0:
                regions['jaw'].append(entry)

        # Fallback ear classification for narrower heads
        if not regions['ears']:
            for entry in all_entries:
                if entry['alat_cm'] >= 5.5 and -6.8 <= entry['dz'] <= 3.2 and entry['d_fwd'] <= -2.5:
                    regions['ears'].append(entry)

        self.sculpt_regions = regions

    def _compute_projected_landmarks(self, cam_pos, cam_rot, fov_h_deg):
        """Project 3D landmarks into normalized [0..1] image coords for clickable face zones."""
        if not self.ch or not self.actor:
            return
        lms = list(_sub().get_face_landmarks(self.ch))
        if not lms:
            return
        xf = self.actor.get_actor_transform()
        fwd = unreal.MathLibrary.get_forward_vector(cam_rot)
        right = unreal.MathLibrary.get_right_vector(cam_rot)
        up = unreal.MathLibrary.get_up_vector(cam_rot)
        aspect = 0.8  # All quality profiles keep exact 4:5 portrait aspect ratio
        tan_h = math.tan(math.radians(fov_h_deg) * 0.5)
        tan_v = tan_h / aspect

        pts = []
        for i, p in enumerate(lms):
            wp = xf.transform_location(p) if abs(p.z - self.eyes_pos.z) > 40 else p
            rel = wp - cam_pos
            dz = rel.dot(fwd)
            if dz <= 1.0:
                continue
            u = 0.5 + (rel.dot(right) / (dz * tan_h)) * 0.5
            v = 0.5 - (rel.dot(up) / (dz * tan_v)) * 0.5
            pts.append({'i': i, 'u': round(u, 4), 'v': round(v, 4)})
        self.projected_points = pts

        by_i = {p['i']: p for p in pts}
        hotspots = {}
        for rname, entries in self.sculpt_regions.items():
            rpts = [by_i[e['i']] for e in entries if e['i'] in by_i]
            if not rpts:
                continue
            us = [p['u'] for p in rpts]
            vs = [p['v'] for p in rpts]
            pad_x = 0.018 if rname in ('nose', 'lips', 'chin') else 0.022
            pad_y = 0.014 if rname in ('brows', 'eyes', 'lips') else 0.018
            hotspots[rname] = {
                'cx': round(0.5 * (min(us) + max(us)), 4),
                'cy': round(0.5 * (min(vs) + max(vs)), 4),
                'x0': round(max(0.0, min(us) - pad_x), 4),
                'y0': round(max(0.0, min(vs) - pad_y), 4),
                'x1': round(min(1.0, max(us) + pad_x), 4),
                'y1': round(min(1.0, max(vs) + pad_y), 4),
            }
        # Synthesize Hair hotspot cleanly over forehead/crown above brows
        if 'brows' in hotspots:
            b = hotspots['brows']
            y1 = round(max(0.10, b['y0'] - 0.01), 4)
            y0 = round(max(0.02, b['y0'] - 0.21), 4)
            x0 = round(max(0.08, b['x0'] - 0.07), 4)
            x1 = round(min(0.92, b['x1'] + 0.07), 4)
            hotspots['hair'] = {
                'cx': round(0.5 * (x0 + x1), 4),
                'cy': round(0.5 * (y0 + y1), 4),
                'x0': x0, 'y0': y0, 'x1': x1, 'y1': y1,
            }
        self.projected_hotspots = hotspots

    # ---------------- Dual-RT Fast Draft + HQ Capture ----------------

    def _export_rt_fast(self, target_rt, draft=False):
        """Export RenderTarget2D to fast JPEG via ImageWriteBlueprintLibrary, with clean PNG fallback."""
        iwbl = getattr(unreal, 'ImageWriteBlueprintLibrary', None)
        img_fmt_cls = getattr(unreal, 'DesiredImageFormat', None)
        opts_cls = getattr(unreal, 'ImageWriteOptions', None)
        if iwbl is not None and img_fmt_cls is not None and opts_cls is not None:
            out_jpg = os.path.join(TMP_DIR, 'live_draft.jpg' if draft else 'live_hq.jpg')
            try:
                if os.path.exists(out_jpg):
                    os.remove(out_jpg)
            except Exception:
                pass
            try:
                opts = opts_cls()
                for attr, val in (
                    ('format', img_fmt_cls.JPG),
                    ('compression_quality', 80 if draft else 92),
                    ('overwrite_file', True),
                    ('async_', False),
                ):
                    try:
                        setattr(opts, attr, val)
                    except Exception:
                        try:
                            opts.set_editor_property(attr.rstrip('_'), val)
                        except Exception:
                            pass
                iwbl.export_to_disk(target_rt, out_jpg, opts)
                if os.path.exists(out_jpg) and os.path.getsize(out_jpg) > 64:
                    with open(out_jpg, 'rb') as fh:
                        return fh.read(), 'image/jpeg'
            except Exception as exc:
                if not self._logged_jpg_fallback:
                    self._logged_jpg_fallback = True
                    _log(f'JPEG fast export fallback to PNG: {exc}')

        out_name = 'live_draft.png' if draft else 'live_hq.png'
        unreal.RenderingLibrary.export_render_target(_world(), target_rt, TMP_DIR.replace('\\', '/'), out_name)
        fp = os.path.join(TMP_DIR, out_name)
        if os.path.exists(fp):
            with open(fp, 'rb') as fh:
                return fh.read(), 'image/png'
        return b'', 'image/png'

    def _save_preview_thumb(self, char_dir, force=False):
        """Save real preview.png portrait into char_dir so Gallery & Photo Mode My Saved always show a portrait."""
        if not char_dir:
            return
        os.makedirs(char_dir, exist_ok=True)
        png_fp = os.path.join(char_dir, 'preview.png')
        if (not force) and os.path.exists(png_fp) and os.path.getsize(png_fp) > 256:
            return
        src_rt = self.rt_photo_hq if (self.photo_mode and self.rt_photo_hq is not None) else self.rt_hq
        if src_rt is not None:
            try:
                unreal.RenderingLibrary.export_render_target(_world(), src_rt, char_dir.replace('\\', '/'), 'preview.png')
                if os.path.exists(png_fp) and os.path.getsize(png_fp) > 256:
                    return
            except Exception as exc:
                _log(f'Preview PNG export note: {exc}')
        if self.latest_png:
            if self.latest_mime == 'image/png' or self.latest_png.startswith(b'\x89PNG'):
                with open(png_fp, 'wb') as fh:
                    fh.write(self.latest_png)
            else:
                with open(os.path.join(char_dir, 'preview.jpg'), 'wb') as fh:
                    fh.write(self.latest_png)

    def capture_frame_now(self, warmup_ticks=3, settle_sec=0.0, draft=False, reinit_grooms=False):
        """Capture latest frame synchronously from main Slate tick generator."""
        if self.photo_mode:
            self._position_photo_camera()
            if self.rt_photo_hq is None or self.rt_photo_draft is None:
                self._create_photo_render_targets()
            target_rt = self.rt_photo_draft if (draft and self.rt_photo_draft is not None) else (self.rt_photo_hq or self.rt_hq)
        else:
            self._position_camera(compute_landmarks=(not draft))
            target_rt = self.rt_draft if (draft and self.rt_draft is not None) else self.rt_hq

        lod_d, lod_hq = self._effective_lod_pair()
        want_lod = 0 if self.photo_mode else (lod_d if draft else lod_hq)
        cc = self.cap.capture_component2d
        cc.set_editor_property('texture_target', target_rt)

        for act in self._all_stage_character_actors():
            try:
                for comp in act.get_components_by_class(unreal.SkeletalMeshComponent):
                    cn = comp.get_name().lower()
                    if self.photo_mode:
                        if cn.startswith('face') or cn.startswith('body'):
                            comp.set_forced_lod(0)
                    elif cn.startswith('face'):
                        comp.set_forced_lod(want_lod)
                for lod_sync in act.get_components_by_class(unreal.LODSyncComponent):
                    lod_sync.set_editor_property('forced_lod', 0)
            except Exception:
                pass

        if not draft:
            if reinit_grooms:
                # Phase 1: pulse viewport realtime + warm up HairStrands GPU resource creation
                yield from self._reinit_grooms_gen()
                cc = self.cap.capture_component2d
                if self.photo_mode:
                    self._position_photo_camera()
                    target_rt = self.rt_photo_hq or self.rt_hq
                else:
                    self._position_camera(compute_landmarks=True)
                    target_rt = self.rt_hq
                cc.set_editor_property('texture_target', target_rt)

                # Drive continuous render-thread ticks (unthrottled capture_scene) + second reinit pulse
                # so dense curly/coily/braided grooms (AfroFade, Coil, Cornrows, UpdoBraids) finish GPU upload 100%!
                total_settle = min(max(float(settle_sec), 1.6), 2.8)
                half_t = total_settle * 0.45
                t1 = time.time() + half_t
                while time.time() < t1:
                    cc.capture_scene()
                    yield
                yield from self._reinit_grooms_gen()
                cc = self.cap.capture_component2d
                cc.set_editor_property('texture_target', target_rt)
                t2 = time.time() + (total_settle - half_t)
                while time.time() < t2:
                    cc.capture_scene()
                    yield
            elif settle_sec > 0.0:
                capped_settle = min(float(settle_sec), 1.0)
                t_start = time.time()
                t_end = t_start + capped_settle
                next_cap = 0.0
                while time.time() < t_end:
                    now = time.time()
                    if now >= next_cap:
                        self._ensure_grooms_applied(force_dirty=False)
                        cc.capture_scene()
                        next_cap = now + 0.16
                    if (now - t_start) >= 0.25 and self._all_grooms_ready():
                        break
                    yield

            self._ensure_grooms_applied(force_dirty=False)

        ticks = 1 if draft else max(2, int(warmup_ticks))
        for _ in range(ticks):
            cc.capture_scene()
            yield

        raw_bytes, mime = self._export_rt_fast(target_rt, draft=draft)
        if raw_bytes:
            self.latest_png = raw_bytes
            self.latest_mime = mime
            self.frame_seq += 1
            if not draft:
                self.hq_seq += 1

    def schedule_refine(self, delays=(2.2, 5.0)):
        now = time.time()
        self._refine_times = [now + d for d in delays]

    def apply_graphics_settings_gen(self, spec):
        if not isinstance(spec, dict):
            raise ValueError('Invalid graphics settings payload')
        old_rs = self.graphics_settings.get('render_scale', 'standard')
        old_strands = bool(self.graphics_settings.get('hair_strands', True))
        old_lumen = bool(self.graphics_settings.get('lumen_gi', False))

        gs = dict(self.graphics_settings)
        preset_in = spec.get('preset')
        if preset_in is not None:
            p = str(preset_in).strip().lower()
            if p in GRAPHICS_PRESETS:
                gs.update(GRAPHICS_PRESETS[p])
            elif p != 'custom':
                raise ValueError(f'Invalid graphics preset: {p}')

        for bk in (
            'lumen_gi', 'lumen_reflections', 'ray_tracing', 'virtual_shadows',
            'hair_strands', 'ambient_occlusion', 'bloom', 'anti_aliasing',
        ):
            if bk in spec and spec[bk] is not None:
                gs[bk] = bool(spec[bk])

        if 'render_scale' in spec and spec['render_scale'] is not None:
            rs = str(spec['render_scale']).strip().lower()
            if rs not in ('standard', 'sharp', 'ultra'):
                raise ValueError(f'Invalid render_scale: {rs}')
            gs['render_scale'] = rs

        if 'photo_resolution' in spec and spec['photo_resolution'] is not None:
            pr = str(spec['photo_resolution']).strip().lower()
            if pr not in ('1080p', '1440p', '4k'):
                raise ValueError(f'Invalid photo_resolution: {pr}')
            gs['photo_resolution'] = pr

        gs['preset'] = self._detect_graphics_preset(gs)
        self.graphics_settings = gs
        self.quality = self._derive_quality_key(gs)
        self._save_graphics_settings()

        need_rt_rebuild = (
            gs['render_scale'] != old_rs
            or gs['hair_strands'] != old_strands
        )
        self._apply_quality_cvars()
        if need_rt_rebuild and self.cap is not None:
            self._create_render_targets()
        if self.ch and self.actor:
            self._ensure_grooms_applied(force_dirty=(gs['hair_strands'] != old_strands))
            if not self.photo_mode:
                self._update_face_frame()
            settle = 0.8 if (gs['hair_strands'] != old_strands or gs['lumen_gi'] != old_lumen) else 0.25
            for _ in range(3):
                yield
            yield from self.capture_frame_now(
                warmup_ticks=4,
                settle_sec=settle,
                draft=False,
                reinit_grooms=bool(gs['hair_strands'] != old_strands),
            )

    def apply_quality_gen(self, quality_name):
        q = str(quality_name or 'balanced').strip().lower()
        if q not in GRAPHICS_PRESETS:
            raise ValueError(f'Invalid quality preset: {q}')
        yield from self.apply_graphics_settings_gen({'preset': q})

    # ---------------- Overlays (3D Scar & Tattoo Deferred Decals) ----------------

    def _clear_overlay_actors(self):
        for _oid, actor in list(self.overlay_actors.items()):
            if actor is not None:
                try:
                    _eas().destroy_actor(actor)
                except Exception:
                    pass
        self.overlay_actors = {}
        self.overlay_mids = {}
        self._overlay_cache = {}
        self._overlay_png_hashes = {}

    def _evict_overlay_cache(self, oid):
        entry = self._overlay_cache.pop(oid, None)
        self._overlay_png_hashes.pop(oid, None)
        actor = self.overlay_actors.pop(oid, None)
        self.overlay_mids.pop(oid, None)
        if actor is None and entry is not None:
            actor = entry.get('actor')
        if actor is not None:
            try:
                _eas().destroy_actor(actor)
            except Exception:
                pass

    def _get_overlay_base_material(self):
        if self.overlay_base_mat is not None:
            return self.overlay_base_mat
        try:
            mat = unreal.load_asset(OVERLAY_DECAL_MAT_PATH)
            if mat is not None:
                self.overlay_base_mat = mat
                return mat
        except Exception:
            pass
        # Graceful fallback: attempt to build a minimal deferred decal material if not yet baked
        try:
            mel = unreal.MaterialEditingLibrary
            asset_tools = unreal.AssetToolsHelpers.get_asset_tools()
            pkg = '/Game/Materials'
            _eal().make_directory(pkg)
            mat = asset_tools.create_asset('M_FaceOverlayDecal', pkg, unreal.Material, unreal.MaterialFactoryNew())
            if mat is not None:
                mat.set_editor_property('material_domain', unreal.MaterialDomain.MD_DEFERRED_DECAL)
                mat.set_editor_property('blend_mode', unreal.BlendMode.BLEND_TRANSLUCENT)
                tex_node = mel.create_material_expression(mat, unreal.MaterialExpressionTextureSampleParameter2D, -380, -80)
                tex_node.set_editor_property('parameter_name', 'Texture')
                op_node = mel.create_material_expression(mat, unreal.MaterialExpressionScalarParameter, -380, 140)
                op_node.set_editor_property('parameter_name', 'Opacity')
                op_node.set_editor_property('default_value', 0.85)
                rgh_node = mel.create_material_expression(mat, unreal.MaterialExpressionScalarParameter, -380, 260)
                rgh_node.set_editor_property('parameter_name', 'Roughness')
                rgh_node.set_editor_property('default_value', 0.72)
                scar_node = mel.create_material_expression(mat, unreal.MaterialExpressionScalarParameter, -380, 380)
                scar_node.set_editor_property('parameter_name', 'ScarDepth')
                scar_node.set_editor_property('default_value', 0.0)
                mul_op = mel.create_material_expression(mat, unreal.MaterialExpressionMultiply, -140, 100)
                mel.connect_material_expressions(tex_node, 'A', mul_op, 'A')
                mel.connect_material_expressions(op_node, '', mul_op, 'B')
                mel.connect_material_property(tex_node, 'RGB', unreal.MaterialProperty.MP_BASE_COLOR)
                mel.connect_material_property(mul_op, '', unreal.MaterialProperty.MP_OPACITY)
                mel.connect_material_property(rgh_node, '', unreal.MaterialProperty.MP_ROUGHNESS)
                mel.recompile_material(mat)
                _eal().save_loaded_asset(mat, only_if_is_dirty=False)
                self.overlay_base_mat = mat
                return mat
        except Exception as exc:
            _log(f'Overlay base material fallback note: {exc}')
        return None

    def _overlay_dir(self):
        if not self.char_name:
            return None
        d = os.path.join(CHARS_FS, self.char_name)
        os.makedirs(d, exist_ok=True)
        return d

    def _save_overlays_meta(self):
        d = self._overlay_dir()
        if not d:
            return
        fp = os.path.join(d, 'overlays.json')
        with open(fp, 'w', encoding='utf-8') as fh:
            json.dump(self.overlays, fh, indent=2)

    def _load_overlays_from_disk(self):
        self._clear_overlay_actors()
        self.overlays = []
        d = self._overlay_dir()
        if not d:
            return
        fp = os.path.join(d, 'overlays.json')
        if not os.path.exists(fp):
            return
        try:
            data = json.load(open(fp, encoding='utf-8'))
            if isinstance(data, list):
                self.overlays = data
        except Exception as exc:
            _log(f'Overlay metadata load skip: {exc}')
        self._rebuild_all_overlay_actors()

    def _sync_overlay_actor(self, ov, png_hash=None):
        oid = ov['id']
        if not self.actor:
            return False
        d = self._overlay_dir()
        if not d:
            return False
        png_fp = os.path.join(d, f'overlay_{oid}.png')
        if not os.path.exists(png_fp):
            return False
        base_mat = self._get_overlay_base_material()
        if base_mat is None:
            return False

        reimported = False
        try:
            cached = self._overlay_cache.get(oid)
            if png_hash is None:
                png_hash = self._overlay_png_hashes.get(oid)
            if png_hash is None:
                with open(png_fp, 'rb') as fh:
                    png_hash = hashlib.sha256(fh.read()).hexdigest()
                self._overlay_png_hashes[oid] = png_hash

            tex = None
            mid = None
            actor = None
            prev_attach = None
            if cached is not None:
                c_actor = cached.get('actor')
                c_mid = cached.get('mid')
                c_tex = cached.get('tex')
                actor_ok = c_actor is not None
                if actor_ok and hasattr(c_actor, 'is_valid'):
                    try:
                        actor_ok = bool(c_actor.is_valid())
                    except Exception:
                        actor_ok = True
                if actor_ok and c_mid is not None:
                    actor = c_actor
                    mid = c_mid
                    prev_attach = cached.get('attach_key')
                    if cached.get('hash') == png_hash and c_tex is not None:
                        tex = c_tex

            if tex is None:
                tex = unreal.RenderingLibrary.import_file_as_texture2d(_world(), png_fp.replace('\\', '/'))
                if tex is None:
                    return False
                reimported = True
                if mid is None:
                    mid = unreal.MaterialLibrary.create_dynamic_material_instance(_world(), base_mat)
                for tparam in ('Texture', 'OverlayTex', 'BaseTexture'):
                    try:
                        mid.set_texture_parameter_value(tparam, tex)
                    except Exception:
                        pass

            visible = bool(ov.get('visible', True))
            opacity = _clamp(ov.get('opacity', 0.85), 0.0, 1.0) if visible else 0.0
            kind = str(ov.get('kind', 'scar')).lower()
            rough = 0.88 if kind == 'scar' else (0.55 if kind == 'tattoo' else 0.65)
            scar_depth = 1.0 if kind == 'scar' else 0.0
            mid.set_scalar_parameter_value('Opacity', float(opacity))
            mid.set_scalar_parameter_value('Roughness', float(rough))
            mid.set_scalar_parameter_value('ScarDepth', float(scar_depth))

            zone = str(ov.get('zone', 'left_cheek')).lower()
            off_x = _clamp(ov.get('offset_x', 0.0), -1.0, 1.0)
            off_y = _clamp(ov.get('offset_y', 0.0), -1.0, 1.0)
            scale = _clamp(ov.get('scale', 1.0), 0.15, 3.0)
            rot_deg = float(ov.get('rotation', 0.0))

            face, body = self._get_mesh_components()

            def _body_sock_pos(sock_name, fallback_vec):
                if body is not None:
                    try:
                        if not hasattr(body, 'does_socket_exist') or body.does_socket_exist(sock_name):
                            sp = body.get_socket_location(sock_name)
                            if sp is not None and (abs(sp.x) + abs(sp.y) + abs(sp.z)) > 1.0:
                                return sp
                    except Exception:
                        pass
                return fallback_vec

            t = self.eyes_pos
            f = self.fwd
            up = unreal.Vector(0, 0, 1)
            sock = 'head'
            if zone == 'left_cheek':
                aim = t + self.left_axis * 4.5 - up * 3.8 + f * 1.5
                origin = aim + self.left_axis * 10.5 + f * 6.5
                base_hw = 4.6
                is_body = False
            elif zone == 'right_cheek':
                aim = t - self.left_axis * 4.5 - up * 3.8 + f * 1.5
                origin = aim - self.left_axis * 10.5 + f * 6.5
                base_hw = 4.6
                is_body = False
            elif zone == 'forehead':
                aim = t + up * 5.2 + f * 2.0
                origin = aim + f * 11.0 + up * 1.0
                base_hw = 5.2
                is_body = False
            elif zone == 'neck':
                aim = t - up * 16.0
                origin = aim + f * 13.0
                base_hw = 6.5
                is_body = True
                sock = 'spine_03'
            elif zone == 'chest':
                aim = _body_sock_pos('spine_03', t - up * 28.5)
                origin = aim + f * 20.0
                base_hw = 9.5
                is_body = True
                sock = 'spine_03'
            elif zone == 'back':
                aim = _body_sock_pos('spine_03', t - up * 29.0)
                origin = aim - f * 22.0
                base_hw = 11.0
                is_body = True
                sock = 'spine_03'
            elif zone == 'left_arm':
                arm_p = _body_sock_pos('upperarm_l', t + self.left_axis * 22.0 - up * 28.0)
                aim = arm_p - up * 7.0
                origin = aim + self.left_axis * 14.0 + f * 3.5
                base_hw = 6.8
                is_body = True
                sock = 'upperarm_l'
            elif zone == 'right_arm':
                arm_p = _body_sock_pos('upperarm_r', t - self.left_axis * 22.0 - up * 28.0)
                aim = arm_p - up * 7.0
                origin = aim - self.left_axis * 14.0 + f * 3.5
                base_hw = 6.8
                is_body = True
                sock = 'upperarm_r'
            else:  # front_face
                aim = t - up * 3.5 + f * 2.0
                origin = aim + f * 12.0
                base_hw = 6.2
                is_body = False

            look_rot = unreal.MathLibrary.find_look_at_rotation(origin, aim)
            r_vec = unreal.MathLibrary.get_right_vector(look_rot)
            u_vec = unreal.MathLibrary.get_up_vector(look_rot)
            shift_scale = 7.5 if is_body else 5.5
            # Place projector cube center AT the target skin surface (aim) so depth reconstruction hits cleanly
            pos = aim + r_vec * (off_x * shift_scale) + u_vec * (off_y * shift_scale)
            rot = unreal.Rotator(roll=look_rot.roll + rot_deg, pitch=look_rot.pitch, yaw=look_rot.yaw)

            depth_cm = 18.0 if is_body else 14.0
            hw_cm = base_hw * scale
            bfwd = unreal.MathLibrary.get_forward_vector(rot)
            brgt = unreal.MathLibrary.get_right_vector(rot)
            bup = unreal.MathLibrary.get_up_vector(rot)
            mid.set_vector_parameter_value('BoxCenter', unreal.LinearColor(pos.x, pos.y, pos.z, 1.0))
            mid.set_vector_parameter_value('BoxFwd', unreal.LinearColor(bfwd.x, bfwd.y, bfwd.z, 1.0))
            mid.set_vector_parameter_value('BoxRight', unreal.LinearColor(brgt.x, brgt.y, brgt.z, 1.0))
            mid.set_vector_parameter_value('BoxUp', unreal.LinearColor(bup.x, bup.y, bup.z, 1.0))
            mid.set_vector_parameter_value('BoxHalfExt', unreal.LinearColor(depth_cm, hw_cm, hw_cm, 1.0))

            spawned_new = False
            if actor is None:
                actor = _eas().spawn_actor_from_class(unreal.StaticMeshActor, pos, rot)
                actor.set_actor_label(f'overlay_{oid}')
                cube = unreal.load_asset('/Engine/BasicShapes/Cube')
                smc = actor.static_mesh_component
                smc.set_editor_property('mobility', unreal.ComponentMobility.MOVABLE)
                if cube is not None:
                    smc.set_static_mesh(cube)
                smc.set_cast_shadow(False)
                smc.set_collision_enabled(unreal.CollisionEnabled.NO_COLLISION)
                try:
                    smc.set_editor_property('bounds_scale', 4.0)
                except Exception:
                    pass
                spawned_new = True
                reimported = True
            actor.set_actor_location_and_rotation(pos, rot, False, True)

            # Engine/BasicShapes/Cube spans [-50..+50] cm in local XYZ
            actor.set_actor_scale3d(unreal.Vector(depth_cm / 50.0, hw_cm / 50.0, hw_cm / 50.0))
            smc = actor.static_mesh_component
            if spawned_new or reimported:
                smc.set_material(0, mid)
            smc.set_visibility(visible)
            actor.set_actor_hidden_in_game(not visible)
            self.overlay_actors[oid] = actor
            self.overlay_mids[oid] = mid

            # Attach to head / spine_03 / upperarm_l / upperarm_r socket so decal follows animations cleanly
            parent = body if (is_body and body is not None) else face
            attach_sock = sock if (is_body and body is not None) else 'head'
            attach_key = (is_body, attach_sock)
            if parent is not None and (spawned_new or prev_attach != attach_key):
                try:
                    actor.attach_to_component(
                        parent, attach_sock,
                        unreal.AttachmentRule.KEEP_WORLD,
                        unreal.AttachmentRule.KEEP_WORLD,
                        unreal.AttachmentRule.KEEP_WORLD,
                        False,
                    )
                except Exception:
                    pass

            self._overlay_cache[oid] = {
                'hash': png_hash,
                'tex': tex,
                'mid': mid,
                'actor': actor,
                'attach_key': attach_key,
            }
        except Exception as exc:
            _log(f'Overlay sync warning ({oid}): {exc}')
        return reimported

    def _rebuild_all_overlay_actors(self, preserve_cache=False):
        if not preserve_cache:
            self._clear_overlay_actors()
        else:
            active_ids = {ov.get('id') for ov in self.overlays}
            for stale_oid in list(self._overlay_cache.keys()):
                if stale_oid not in active_ids:
                    self._evict_overlay_cache(stale_oid)
        for ov in self.overlays:
            self._sync_overlay_actor(ov)

    def _archive_overlay_png(self, oid, raw_bytes=None):
        """Copy an overlay PNG into UNDO_OVERLAYS_DIR/<sha256>.png so Undo restores deleted/repainted layers."""
        try:
            os.makedirs(UNDO_OVERLAYS_DIR, exist_ok=True)
            data = raw_bytes
            if data is None:
                d = self._overlay_dir()
                if not d:
                    return None
                fp = os.path.join(d, f'overlay_{oid}.png')
                if not os.path.isfile(fp):
                    return None
                with open(fp, 'rb') as fh:
                    data = fh.read()
            if not data:
                return None
            h = hashlib.sha256(data).hexdigest()
            dst = os.path.join(UNDO_OVERLAYS_DIR, f'{h}.png')
            if not os.path.exists(dst):
                with open(dst, 'wb') as fh:
                    fh.write(data)
            return h
        except Exception:
            return None

    def apply_overlays_gen(self, body, _skip_undo=False):
        if not self.ch:
            raise RuntimeError('No active character')
        draft = bool(body.get('draft', False))
        action = str(body.get('action', 'upsert')).strip().lower()
        raw_id = body.get('id')
        if not _skip_undo:
            if action in ('clear', 'delete'):
                undo_key = None
            else:
                oid_key = _safe_name(raw_id) if raw_id else 'new'
                undo_key = _undo_key_for_spec(f'overlays:{oid_key}', {k: v for k, v in body.items() if k not in ('id', 'action', 'png_base64')})
            self._maybe_push_undo(undo_key, is_draft=draft)

        d = self._overlay_dir()
        reimported = False
        if action == 'clear':
            for ov in self.overlays:
                self._archive_overlay_png(ov['id'])
            self._clear_overlay_actors()
            for ov in self.overlays:
                fp = os.path.join(d, f"overlay_{ov['id']}.png")
                if os.path.exists(fp):
                    try:
                        os.remove(fp)
                    except Exception:
                        pass
            self.overlays = []
            self._save_overlays_meta()
        elif action == 'delete':
            oid = _safe_name(body.get('id', ''))
            self._archive_overlay_png(oid)
            self._evict_overlay_cache(oid)
            self.overlays = [o for o in self.overlays if o.get('id') != oid]
            fp = os.path.join(d, f'overlay_{oid}.png')
            if os.path.exists(fp):
                try:
                    os.remove(fp)
                except Exception:
                    pass
            self._save_overlays_meta()
        else:  # upsert / update
            oid = _safe_name(raw_id) if raw_id else f'ov_{int(time.time() * 1000) % 1000000}_{len(self.overlays) + 1}'
            existing = next((o for o in self.overlays if o.get('id') == oid), None)
            if existing is None:
                existing = {
                    'id': oid,
                    'name': str(body.get('name') or f'Layer {len(self.overlays) + 1}')[:48],
                    'kind': str(body.get('kind') or 'scar').lower(),
                    'zone': str(body.get('zone') or 'left_cheek').lower(),
                    'offset_x': 0.0,
                    'offset_y': 0.0,
                    'scale': 1.0,
                    'rotation': 0.0,
                    'opacity': 0.85,
                    'visible': True,
                }
                self.overlays.append(existing)

            for k in ('name', 'kind', 'zone'):
                if k in body and body[k] is not None:
                    existing[k] = str(body[k])[:48] if k == 'name' else str(body[k]).lower()
            for k in ('offset_x', 'offset_y', 'scale', 'rotation', 'opacity'):
                if k in body and body[k] is not None:
                    existing[k] = round(float(body[k]), 3)
            if 'visible' in body and body['visible'] is not None:
                existing['visible'] = bool(body['visible'])

            png_hash = None
            png_b64 = body.get('png_base64')
            if png_b64:
                if ',' in png_b64 and png_b64.lstrip().startswith('data:'):
                    png_b64 = png_b64.split(',', 1)[1]
                raw_png = base64.b64decode(png_b64)
                png_hash = hashlib.sha256(raw_png).hexdigest()
                if self._overlay_png_hashes.get(oid) != png_hash:
                    # Archive previous version before overwriting on disk
                    self._archive_overlay_png(oid)
                    with open(os.path.join(d, f'overlay_{oid}.png'), 'wb') as fh:
                        fh.write(raw_png)
                    self._archive_overlay_png(oid, raw_bytes=raw_png)
                    self._overlay_png_hashes[oid] = png_hash

            self._save_overlays_meta()
            reimported = bool(self._sync_overlay_actor(existing, png_hash=png_hash))

        self.dirty = True
        settle = 0.0 if draft else (0.5 if reimported else 0.0)
        yield from self.capture_frame_now(warmup_ticks=1 if draft else (3 if reimported else 2), settle_sec=settle, draft=draft)

    # ---------------- Emotes, Show-Teeth & Talking ----------------

    def _load_emote_anim(self, emote_id):
        if emote_id in self._emote_cache:
            return self._emote_cache[emote_id]
        paths, _default_pos = EMOTE_ANIMS.get(emote_id, ([], 0.5))
        for p in paths:
            try:
                seq = unreal.load_asset(p)
                if seq is not None:
                    self._emote_cache[emote_id] = seq
                    return seq
            except Exception:
                pass
        _log(f'Emote animation not found for {emote_id}: {paths}')
        return None

    def _ensure_face_riglogic(self, face):
        """Attach ABP_Face_PostProcess (RigLogic) onto Face component only (never mutate SkeletalMesh asset)."""
        if face is None:
            return None
        if self._face_pp_cls is None:
            try:
                self._face_pp_cls = unreal.load_class(None, FACE_PP_ANIM_BP_PATH)
            except Exception as exc:
                _log(f'ABP_Face_PostProcess load note: {exc}')
        try:
            face.set_editor_property('disable_post_process_blueprint', False)
            face.set_update_animation_in_editor(True)
            face.set_enable_animation(True)
            if self._face_pp_cls is not None and face.get_post_process_instance() is None:
                face.set_override_post_process_anim_bp(self._face_pp_cls)
        except Exception as exc:
            _log(f'Face RigLogic setup note: {exc}')
        return face

    def _clear_face_emote_curves(self, face):
        """Reset Face component cleanly back to neutral bind pose synchronously."""
        if face is None:
            return
        try:
            face.set_animation_mode(unreal.AnimationMode.ANIMATION_BLUEPRINT)
            face.override_animation_data(None, is_looping=False, is_playing=False, position=0.0)
            face.set_animation_mode(unreal.AnimationMode.ANIMATION_BLUEPRINT)
            face.set_override_post_process_anim_bp(None)
        except Exception:
            pass
        self._active_emote_curves.clear()

    def _pulse_anim_eval_gen(self, ticks=1):
        """Yield one Slate tick after synchronous override_animation_data evaluation."""
        for _ in range(max(1, int(ticks))):
            yield

    def _apply_emote_curves_sync(self, face, emote, pos_norm=None, jaw_override=None):
        """Evaluate MetaHuman 4D mocap / custom facial animation synchronously through ABP_Face_PostProcess RigLogic."""
        if face is None:
            return
        self._ensure_face_riglogic(face)
        seq = self._load_emote_anim(emote)
        if seq is None:
            return
        _paths, default_pos = EMOTE_ANIMS.get(emote, ([], 0.5))
        dur = max(0.001, float(seq.get_play_length()))
        seq_path = ''
        try:
            seq_path = str(seq.get_path_name())
        except Exception:
            seq_path = ''
        is_custom_pose = '/Game/Animations/' in seq_path

        if is_custom_pose:
            # Custom baked emotes (AS_Emote_ShowTeeth, AS_Emote_Crying) hold their peak pose at position 0.0
            t = 0.0
        elif emote == 'talk':
            # Scrub across active speech/jaw/lip motion window (0.4s..13.0s) of FaceROM
            p = float(pos_norm if pos_norm is not None else default_pos) % 1.0
            t = _clamp(0.4 + p * min(12.6, max(0.5, dur - 0.5)), 0.0, dur)
        elif emote == 'show_teeth':
            if jaw_override is not None:
                # FaceROM 0.8s..2.72s smoothly opens jaw from subtle to wide teeth view
                t = _clamp(0.9 + _clamp(jaw_override, 0.0, 1.0) * 1.85, 0.0, dur)
            elif pos_norm is None or abs(float(pos_norm) - 0.5) < 0.02:
                t = _clamp(0.50 * dur, 0.0, dur)
            else:
                t = _clamp(0.6 + _clamp(pos_norm, 0.0, 1.0) * 2.2, 0.0, dur)
        elif emote == 'crying':
            if pos_norm is None or abs(float(pos_norm) - 0.5) < 0.02:
                t = _clamp(0.463 * dur, 0.0, dur)
            else:
                t = _clamp(float(pos_norm) * dur, 0.0, dur)
        elif pos_norm is None or abs(float(pos_norm) - 0.5) < 0.02:
            # Clicking an emote button sends position=0.5 -> jump straight to the measured peak expression frame!
            t = _clamp(default_pos * dur, 0.0, dur)
        else:
            t = _clamp(float(pos_norm) * dur, 0.0, dur)

        # Toggle out of single-node first so override_animation_data ALWAYS runs InitAnim -> TickAnimation -> RefreshBoneTransforms synchronously!
        face.set_animation_mode(unreal.AnimationMode.ANIMATION_BLUEPRINT)
        face.override_animation_data(seq, is_looping=False, is_playing=False, position=float(t))

    def _reset_emote_to_neutral_silent(self):
        if self.current_emote == 'neutral':
            return
        face, _body = self._get_mesh_components()
        self._clear_face_emote_curves(face)
        self.current_emote = 'neutral'
        self.emote_pos = 0.0

    def apply_emote_gen(self, body):
        if not self.ch:
            raise RuntimeError('No active character')
        emote = str(body.get('emote', 'neutral')).strip().lower()
        draft = bool(body.get('draft', emote == 'talk'))
        has_pos = 'position' in body and body['position'] is not None
        face, _body = self._get_mesh_components()

        if emote == 'neutral':
            self._clear_face_emote_curves(face)
            self.current_emote = 'neutral'
            self.emote_pos = 0.0
            yield from self.capture_frame_now(warmup_ticks=1 if draft else 3, draft=draft)
            return

        _paths, default_pos = EMOTE_ANIMS.get(emote, ([], 0.5))
        pos_in = _clamp(body['position'], 0.0, 1.0) if has_pos else None
        if face is not None:
            self._apply_emote_curves_sync(face, emote, pos_norm=pos_in)
        self.current_emote = emote
        self.emote_pos = round(pos_in if pos_in is not None else default_pos, 3)
        yield from self.capture_frame_now(warmup_ticks=1 if draft else 3, draft=draft)

    # ---------------- Snapshot / Undo / Redo ----------------

    def _capture_snapshot(self):
        if not self.ch:
            return None
        st = self.read_state()
        coeffs = []
        try:
            coeffs = [round(float(x), 5) for x in _sub().get_face_model_coefficients(self.ch)]
        except Exception:
            pass
        ov_archives = {}
        for ov in self.overlays:
            oid = ov.get('id')
            if oid:
                h = self._archive_overlay_png(oid)
                if h:
                    ov_archives[oid] = h
        return {
            'base_preset': self.base_preset,
            'face_coeffs': coeffs,
            'sculpt_values': copy.deepcopy(self.sculpt_values),
            'sculpt_eff': copy.deepcopy(self.sculpt_eff),
            'blend_weights': copy.deepcopy(self.blend_weights),
            'skin': copy.deepcopy(st.get('skin', {})),
            'fantasy_tint': copy.deepcopy(self.fantasy_tint),
            'freckles': copy.deepcopy(st.get('freckles', {})),
            'accents': copy.deepcopy(st.get('accents', {})),
            'eyes': copy.deepcopy(st.get('eyes', {})),
            'limbal_preset': self.limbal_preset,
            'makeup': copy.deepcopy(st.get('makeup', {})),
            'teeth': copy.deepcopy(st.get('teeth', {})),
            'grooms': copy.deepcopy(st.get('grooms', {})),
            'groom_params': copy.deepcopy(st.get('groom_params', {})),
            'body': {b['name']: b['value'] for b in st.get('body', [])},
            'body_unlock_ranges': bool(self.body_unlock_ranges),
            'bust_simple': copy.deepcopy(self.bust_simple),
            'outfit': self.outfit_mode,
            'outfit_style': dict(self.outfit_style),
            'overlays': copy.deepcopy(self.overlays),
            'overlay_archives': ov_archives,
        }

    def _push_undo_now(self):
        snap = self._capture_snapshot()
        if snap is None:
            return
        self.undo_stack.append(snap)
        if len(self.undo_stack) > 30:
            self.undo_stack.pop(0)
        self.redo_stack.clear()

    def _maybe_push_undo(self, control_key=None, is_draft=False):
        """Push one undo step per committed edit or once per distinct control drag gesture."""
        if not is_draft:
            if control_key is not None and self._drag_undo_key == control_key:
                # Gesture already pushed pre-drag snapshot on first draft event; avoid duplicate undo step
                self._drag_undo_key = None
                return
            self._drag_undo_key = None
            self._push_undo_now()
            return
        if control_key is None:
            self._drag_undo_key = None
            self._push_undo_now()
            return
        if self._drag_undo_key != control_key:
            self._drag_undo_key = control_key
            self._push_undo_now()

    def _apply_eye_dict_to_struct(self, eye_struct, eye_dict):
        for part in ('iris', 'pupil', 'cornea', 'sclera'):
            vals = eye_dict.get(part)
            if not vals:
                continue
            subp = eye_struct.get_editor_property(part)
            for k, v in vals.items():
                prop_k = 'pattern' if k == 'iris_pattern' else ('rotation' if k == 'iris_rotation' else k)
                try:
                    if prop_k == 'pattern':
                        subp.set_editor_property(
                            prop_k,
                            _enum_by_name(unreal.MetaHumanCharacterEyesIrisPattern, v, unreal.MetaHumanCharacterEyesIrisPattern.IRIS001),
                        )
                    elif prop_k == 'blend_method':
                        subp.set_editor_property(
                            prop_k,
                            _enum_by_name(unreal.MetaHumanCharacterEyesBlendMethod, v, unreal.MetaHumanCharacterEyesBlendMethod.STRUCTURAL),
                        )
                    elif isinstance(v, str) and v.startswith('#'):
                        subp.set_editor_property(prop_k, _linear_from_hex(v))
                    elif isinstance(v, bool):
                        subp.set_editor_property(prop_k, v)
                    else:
                        subp.set_editor_property(prop_k, float(v))
                except Exception as exc:
                    _log(f'Eye prop skip {part}.{prop_k}: {exc}')
            eye_struct.set_editor_property(part, subp)

    def _restore_snapshot_gen(self, snap, scopes=None, current_snap=None):
        """Apply a snapshot (or selected scopes) back onto self.ch, diffing scopes for instant Undo/Redo."""
        if not self.ch or not snap:
            return
        all_scopes = scopes is None
        want = set(scopes or [])
        sub = _sub()
        need_groom_settle = False
        need_seam_sync = False
        body_did_change = False

        # When restoring full snapshots (Undo/Redo/Reset All), diff against current state so unchanged scopes are skipped!
        cur_snap = current_snap
        if all_scopes and cur_snap is None:
            cur_snap = self._capture_snapshot()

        def scope_changed(name):
            if not all_scopes:
                return name in want or (name == 'face' and 'sculpt' in want)
            if cur_snap is None:
                return True
            if name == 'face':
                return (
                    snap.get('face_coeffs') != cur_snap.get('face_coeffs')
                    or snap.get('sculpt_values') != cur_snap.get('sculpt_values')
                    or snap.get('sculpt_eff') != cur_snap.get('sculpt_eff')
                    or snap.get('blend_weights') != cur_snap.get('blend_weights')
                )
            if name == 'skin':
                return (
                    snap.get('skin') != cur_snap.get('skin')
                    or snap.get('freckles') != cur_snap.get('freckles')
                    or snap.get('accents') != cur_snap.get('accents')
                    or snap.get('fantasy_tint') != cur_snap.get('fantasy_tint')
                )
            if name == 'eyes':
                return (
                    snap.get('eyes') != cur_snap.get('eyes')
                    or snap.get('limbal_preset') != cur_snap.get('limbal_preset')
                )
            if name == 'makeup':
                return snap.get('makeup') != cur_snap.get('makeup')
            if name == 'teeth':
                return snap.get('teeth') != cur_snap.get('teeth')
            if name == 'hair':
                return (
                    snap.get('grooms') != cur_snap.get('grooms')
                    or snap.get('groom_params') != cur_snap.get('groom_params')
                )
            if name == 'body':
                return (
                    snap.get('body') != cur_snap.get('body')
                    or snap.get('bust_simple') != cur_snap.get('bust_simple')
                    or snap.get('body_unlock_ranges') != cur_snap.get('body_unlock_ranges')
                )
            if name == 'outfit':
                return (
                    snap.get('outfit') != cur_snap.get('outfit')
                    or snap.get('outfit_style') != cur_snap.get('outfit_style')
                )
            if name == 'overlays':
                return (
                    snap.get('overlays') != cur_snap.get('overlays')
                    or snap.get('overlay_archives') != cur_snap.get('overlay_archives')
                )
            return True

        # 1. Face geometry (sculpt / blend)
        if scope_changed('face'):
            coeffs = snap.get('face_coeffs')
            if coeffs:
                try:
                    sub.set_face_model_coefficients(self.ch, [float(x) for x in coeffs])
                    sub.commit_face_state(self.ch)
                except Exception as exc:
                    _log(f'Restore face coeffs note: {exc}')
            self.sculpt_values = copy.deepcopy(snap.get('sculpt_values', {}))
            self.sculpt_eff = copy.deepcopy(snap.get('sculpt_eff', {}))
            self.blend_weights = copy.deepcopy(snap.get('blend_weights', {}))
            self._classify_landmarks()

        # 2. Skin / Freckles / Accents
        if scope_changed('skin'):
            cur = self.ch.get_editor_property('skin_settings')
            sk_d = snap.get('skin') or {}
            if sk_d:
                sk = cur.get_editor_property('skin')
                for k, v in sk_d.items():
                    if k == 'fantasy_tint':
                        continue
                    try:
                        if k in ('face_texture_index', 'body_texture_index'):
                            sk.set_editor_property(k, int(v))
                        elif k == 'show_top_underwear':
                            sk.set_editor_property(k, bool(v))
                        elif isinstance(v, str) and v.startswith('#'):
                            sk.set_editor_property(k, _linear_from_hex(v))
                        else:
                            sk.set_editor_property(k, float(v))
                    except Exception:
                        pass
                cur.set_editor_property('skin', sk)
            fr_d = snap.get('freckles') or {}
            if fr_d:
                fr = cur.get_editor_property('freckles')
                for k, v in fr_d.items():
                    try:
                        if k == 'mask':
                            fr.set_editor_property(
                                'mask',
                                _enum_by_name(unreal.MetaHumanCharacterFrecklesMask, v, unreal.MetaHumanCharacterFrecklesMask.NONE),
                            )
                        else:
                            fr.set_editor_property(k, float(v))
                    except Exception:
                        pass
                cur.set_editor_property('freckles', fr)
            ac_d = snap.get('accents') or {}
            if ac_d:
                ac = cur.get_editor_property('accents')
                for reg_name, vals in ac_d.items():
                    try:
                        reg = ac.get_editor_property(reg_name)
                        for k, v in vals.items():
                            reg.set_editor_property(k, float(v))
                        ac.set_editor_property(reg_name, reg)
                    except Exception:
                        pass
                cur.set_editor_property('accents', ac)
            sub.commit_skin_settings(self.ch, cur)
            ft_d = snap.get('fantasy_tint')
            if ft_d is None and isinstance(sk_d.get('fantasy_tint'), dict):
                ft_d = sk_d['fantasy_tint']
            if isinstance(ft_d, dict):
                self.fantasy_tint = {
                    'enabled': bool(ft_d.get('enabled', False)),
                    'color': str(ft_d.get('color') or '#ffffff'),
                    'intensity': round(_clamp(ft_d.get('intensity', 0.65), 0.0, 1.0), 3),
                }
            elif all_scopes:
                self.fantasy_tint = {'enabled': False, 'color': '#ffffff', 'intensity': 0.65}
            self._apply_fantasy_skin_tint()

        # 3. Eyes (left & right)
        if scope_changed('eyes'):
            ey_d = snap.get('eyes') or {}
            if ey_d:
                es = self.ch.get_editor_property('eyes_settings')
                left_d = ey_d.get('left') or ey_d
                right_d = ey_d.get('right') or ey_d
                el = es.get_editor_property('eye_left')
                self._apply_eye_dict_to_struct(el, left_d)
                es.set_editor_property('eye_left', el)
                er = es.get_editor_property('eye_right')
                self._apply_eye_dict_to_struct(er, right_d)
                es.set_editor_property('eye_right', er)
                sub.commit_eyes_settings(self.ch, es)
            if 'limbal_preset' in snap:
                self.limbal_preset = str(snap.get('limbal_preset') or 'natural')

        # 4. Makeup
        if scope_changed('makeup'):
            mk_d = snap.get('makeup') or {}
            if mk_d:
                ms = self.ch.get_editor_property('makeup_settings')
                enum_map = {
                    'eyes': unreal.MetaHumanCharacterEyeMakeupType,
                    'blush': unreal.MetaHumanCharacterBlushMakeupType,
                    'lips': unreal.MetaHumanCharacterLipsMakeupType,
                }
                for part in ('foundation', 'eyes', 'blush', 'lips'):
                    vals = mk_d.get(part)
                    if not vals:
                        continue
                    subp = ms.get_editor_property(part)
                    for k, v in vals.items():
                        try:
                            if k == 'type' and part in enum_map:
                                subp.set_editor_property('type', _enum_by_name(enum_map[part], v, getattr(enum_map[part], 'NONE')))
                            elif isinstance(v, str) and v.startswith('#'):
                                subp.set_editor_property(k, _linear_from_hex(v))
                            elif isinstance(v, bool):
                                subp.set_editor_property(k, v)
                            elif k == 'preset_index':
                                subp.set_editor_property(k, int(v))
                            else:
                                subp.set_editor_property(k, float(v))
                        except Exception:
                            pass
                    ms.set_editor_property(part, subp)
                sub.commit_makeup_settings(self.ch, ms)

        # 5. Teeth
        if scope_changed('teeth'):
            td = snap.get('teeth') or {}
            if td:
                hm = self.ch.get_editor_property('head_model_settings')
                teeth = hm.get_editor_property('teeth')
                for k, v in td.items():
                    if k == 'enable_show_teeth_expression':
                        continue
                    try:
                        if isinstance(v, str) and v.startswith('#'):
                            teeth.set_editor_property(k, _linear_from_hex(v))
                        elif isinstance(v, bool):
                            teeth.set_editor_property(k, v)
                        else:
                            teeth.set_editor_property(k, float(v))
                    except Exception:
                        pass
                hm.set_editor_property('teeth', teeth)
                sub.commit_head_model_settings(self.ch, hm)

        # 6. Hair / Grooms (also clear slots NOT in want_grooms back to 'None'!)
        if scope_changed('hair'):
            cur_grooms, cur_params = self._read_active_grooms()
            want_grooms = snap.get('grooms') or {}
            want_params = snap.get('groom_params') or {}
            slots_diff = {}
            for slot in GROOM_FOLDERS.keys():
                cur_v = cur_grooms.get(slot, '') or 'None'
                want_v = want_grooms.get(slot, '') or 'None'
                if cur_v != want_v:
                    slots_diff[slot] = want_v
            params_diff = {}
            for slot, pvals in want_params.items():
                if not pvals:
                    continue
                if slot in slots_diff or cur_params.get(slot) != pvals:
                    params_diff[slot] = pvals
            if slots_diff or params_diff:
                changed_s, changed_p = self._apply_grooms_sync({'slots': slots_diff, 'params': params_diff})
                need_groom_settle = bool(changed_s or changed_p)
                if changed_s:
                    need_seam_sync = True
                    _collect_garbage()

        # 7. Body
        if scope_changed('body'):
            if 'body_unlock_ranges' in snap:
                self.body_unlock_ranges = bool(snap['body_unlock_ranges'])
            bd = snap.get('body') or {}
            if bd:
                constraints = list(sub.get_body_constraints(self.ch, False))
                changed = False
                for c in constraints:
                    cname = str(c.get_editor_property('name'))
                    if cname in bd:
                        c.set_editor_property('is_active', True)
                        c.set_editor_property('target_measurement', float(bd[cname]))
                        changed = True
                if changed:
                    sub.set_body_constraints(self.ch, constraints)
                    sub.commit_body_state(self.ch)
                    body_did_change = True
                    need_seam_sync = True
                    self._update_face_frame()
                    self._apply_lights_inplace()
            if 'bust_simple' in snap:
                self.bust_simple = copy.deepcopy(snap['bust_simple'])

        # 8. Outfit (0ms visibility toggle + tint; NEVER sets need_groom_settle!)
        if scope_changed('outfit'):
            want_outfit = snap.get('outfit')
            if want_outfit and want_outfit != self.outfit_mode:
                self._apply_outfit_sync(want_outfit, None)
            want_ostyle = snap.get('outfit_style')
            if isinstance(want_ostyle, dict):
                self._apply_outfit_style_sync(want_ostyle, actor=self.actor)

        # 9. Overlays (restore deleted/overwritten PNGs from undo archive before rebuilding actors!)
        if scope_changed('overlays') or body_did_change:
            if scope_changed('overlays') and 'overlays' in snap:
                self.overlays = copy.deepcopy(snap['overlays'])
                d = self._overlay_dir()
                ov_archives = snap.get('overlay_archives') or {}
                if d and ov_archives:
                    for ov in self.overlays:
                        oid = ov.get('id')
                        arch_h = ov_archives.get(oid)
                        if not oid or not arch_h:
                            continue
                        arch_fp = os.path.join(UNDO_OVERLAYS_DIR, f'{arch_h}.png')
                        dst_fp = os.path.join(d, f'overlay_{oid}.png')
                        if os.path.isfile(arch_fp):
                            need_copy = (not os.path.isfile(dst_fp)) or (self._overlay_png_hashes.get(oid) != arch_h)
                            if need_copy:
                                try:
                                    shutil.copy2(arch_fp, dst_fp)
                                    self._overlay_png_hashes[oid] = arch_h
                                except Exception:
                                    pass
                self._save_overlays_meta()
            self._rebuild_all_overlay_actors(preserve_cache=True)

        if need_groom_settle:
            for _ in range(3):
                yield
            self._post_assembly_sync(force_groom_dirty=True, sync_seam=need_seam_sync)
            self._update_face_frame()
            yield from self.capture_frame_now(warmup_ticks=4, settle_sec=2.4, draft=False, reinit_grooms=True)
            self.schedule_refine((1.8,))
        else:
            if need_seam_sync:
                self._post_assembly_sync(force_groom_dirty=False, sync_seam=True)
            yield from self.capture_frame_now(warmup_ticks=2, draft=False)

    def undo_gen(self):
        if not self.ch or not self.undo_stack:
            return
        self._drag_undo_key = None
        cur = self._capture_snapshot()
        prev = self.undo_stack.pop()
        if cur is not None:
            self.redo_stack.append(cur)
        self.dirty = True
        yield from self._restore_snapshot_gen(prev, scopes=None, current_snap=cur)

    def redo_gen(self):
        if not self.ch or not self.redo_stack:
            return
        self._drag_undo_key = None
        cur = self._capture_snapshot()
        nxt = self.redo_stack.pop()
        if cur is not None:
            self.undo_stack.append(cur)
        self.dirty = True
        yield from self._restore_snapshot_gen(nxt, scopes=None, current_snap=cur)

    def reset_scope_gen(self, scope):
        if not self.ch:
            raise RuntimeError('No active character')
        sc = str(scope or 'all').strip().lower()
        if sc == 'overlays':
            # apply_overlays_gen pushes its own single undo snapshot (avoid duplicate undo!)
            yield from self.apply_overlays_gen({'action': 'clear'})
            return
        self._maybe_push_undo(None)
        if not self.starter_snapshot:
            return
        if sc == 'all':
            self._set_progress('Resetting character to starter defaults...', 40)
            try:
                yield from self._restore_snapshot_gen(self.starter_snapshot, scopes=None)
            finally:
                self._set_progress('Ready', 100)
        elif sc == 'makeup':
            clean_makeup = {
                'makeup': {
                    'foundation': {'apply_foundation': False, 'intensity': 0.0},
                    'eyes': {'type': 'None', 'opacity': 0.0},
                    'blush': {'type': 'None', 'intensity': 0.0},
                    'lips': {'type': 'None', 'opacity': 0.0},
                }
            }
            yield from self._restore_snapshot_gen(clean_makeup, scopes=['makeup'])
        else:
            yield from self._restore_snapshot_gen(self.starter_snapshot, scopes=[sc])
        self.dirty = True

    def apply_archetype_gen(self, spec):
        """Apply a 1-click undoable Fantasy / Style Archetype recipe (ears, skin, eyes, fangs, optional makeup)."""
        if not self.ch:
            raise RuntimeError('No active character')
        arch_id = str((spec or {}).get('archetype') or (spec or {}).get('id') or (spec or {}).get('preset') or '').strip().lower()
        recipe = ARCHETYPE_RECIPES.get(arch_id)
        if recipe is None:
            raise ValueError(f'Unknown archetype: {arch_id}')
        self._maybe_push_undo(None)
        if self.current_emote != 'neutral':
            self._reset_emote_to_neutral_silent()
        sub = _sub()

        # 1. Reset any existing sculpt offsets cleanly to 0 before applying archetype sculpt recipe
        existing_controls = set()
        for k in list(self.sculpt_eff.keys()):
            base_k = k.split(':', 1)[0]
            if '.' in base_k and abs(float(self.sculpt_eff.get(k, 0.0))) > 1e-4:
                existing_controls.add(base_k)
        for base_k in existing_controls:
            reg, ctrl = base_k.split('.', 1)
            self._apply_sculpt_slider_sync(reg, ctrl, 0.0, symmetry='both')
        for reg, ctrl, val in recipe.get('sculpt', []):
            self._apply_sculpt_slider_sync(reg, ctrl, val, symmetry='both')

        # 2. Skin + Fantasy Tint
        sk_spec = recipe.get('skin') or {}
        if sk_spec:
            cur = self.ch.get_editor_property('skin_settings')
            sk = cur.get_editor_property('skin')
            for k, v in sk_spec.items():
                try:
                    if k in ('face_texture_index', 'body_texture_index'):
                        sk.set_editor_property(k, int(v))
                    else:
                        sk.set_editor_property(k, float(v))
                except Exception:
                    pass
            cur.set_editor_property('skin', sk)
            sub.commit_skin_settings(self.ch, cur)
        ft_spec = recipe.get('fantasy_tint')
        if isinstance(ft_spec, dict):
            self.fantasy_tint = {
                'enabled': bool(ft_spec.get('enabled', False)),
                'color': str(ft_spec.get('color') or '#ffffff'),
                'intensity': round(_clamp(ft_spec.get('intensity', 0.65), 0.0, 1.0), 3),
            }
            self._apply_fantasy_skin_tint()

        # 3. Eyes
        eye_spec = recipe.get('eyes') or {}
        if eye_spec:
            es = self.ch.get_editor_property('eyes_settings')
            for side in ('eye_left', 'eye_right'):
                e_obj = es.get_editor_property(side)
                self._apply_eye_dict_to_struct(e_obj, eye_spec)
                es.set_editor_property(side, e_obj)
            sub.commit_eyes_settings(self.ch, es)

        # 4. Teeth / Fangs
        teeth_spec = recipe.get('teeth') or {}
        if teeth_spec:
            try:
                hm = self.ch.get_editor_property('head_model_settings')
                teeth = hm.get_editor_property('teeth')
                for k, v in teeth_spec.items():
                    try:
                        teeth.set_editor_property(k, float(v))
                    except Exception:
                        pass
                hm.set_editor_property('teeth', teeth)
                sub.commit_head_model_settings(self.ch, hm)
            except Exception:
                pass

        # 5. Optional subtle makeup accent
        mk_spec = recipe.get('makeup') or {}
        if mk_spec:
            ms = self.ch.get_editor_property('makeup_settings')
            enum_map = {
                'eyes': unreal.MetaHumanCharacterEyeMakeupType,
                'blush': unreal.MetaHumanCharacterBlushMakeupType,
                'lips': unreal.MetaHumanCharacterLipsMakeupType,
            }
            for part, vals in mk_spec.items():
                try:
                    subp = ms.get_editor_property(part)
                    for k, v in vals.items():
                        if k == 'type' and part in enum_map:
                            subp.set_editor_property('type', _enum_by_name(enum_map[part], v, getattr(enum_map[part], 'NONE')))
                        elif isinstance(v, str) and v.startswith('#'):
                            subp.set_editor_property(k, _linear_from_hex(v))
                        elif isinstance(v, bool):
                            subp.set_editor_property(k, v)
                        else:
                            subp.set_editor_property(k, float(v))
                    ms.set_editor_property(part, subp)
                except Exception:
                    pass
            sub.commit_makeup_settings(self.ch, ms)

        self.dirty = True
        try:
            _sub().assemble_for_preview(character=self.ch)
            _finish_groom_bindings_cmd()
        except Exception as exc:
            _log(f'Archetype groom refresh note: {exc}')
        for _ in range(2):
            yield
        self._post_assembly_sync(force_groom_dirty=True, sync_seam=False)
        self._update_face_frame()
        yield from self.capture_frame_now(warmup_ticks=4, settle_sec=2.4, draft=False, reinit_grooms=True)
        self.schedule_refine((1.8,))

    def randomize_scope_gen(self, scope='all', mode='human', keep_gender=True, include_makeup=None):
        if not self.ch:
            raise RuntimeError('No active character')
        sc = str(scope or 'all').strip().lower()
        wild = str(mode or 'human').strip().lower() == 'wild'
        keep_g = bool(keep_gender)
        cur_gender = self._current_gender()
        is_male = (cur_gender == 'male')
        if include_makeup is None:
            do_makeup = (not is_male) or wild
        else:
            do_makeup = bool(include_makeup)
        self._maybe_push_undo(None)
        rng = random.Random()
        sub = _sub()
        need_groom_settle = False

        try:
            if sc in ('body', 'all'):
                self._set_progress('Randomizing body proportions...', 18)
                if keep_g and not wild:
                    body_pool = (
                        ['fit', 'slim', 'athletic', 'shredded', 'broad', 'soft', 'heavy', 'tall']
                        if is_male else
                        ['fit', 'slim', 'petite', 'athletic', 'busty', 'hourglass', 'curvy', 'soft', 'tall']
                    )
                else:
                    body_pool = list(BODY_PRESET_TARGETS.keys())
                preset_id = rng.choice(body_pool)
                self._apply_body_preset_sync(preset_id, jitter=0.10 if wild else 0.05, unlock=False)

            if sc in ('face', 'all'):
                self._set_progress('Randomizing facial structure...', 32)
                if keep_g:
                    face_pool = [p[0] for p in PRESET_META if p[1] == cur_gender]
                else:
                    face_pool = [p[0] for p in PRESET_META]
                picks = rng.sample(face_pool, k=min(3, len(face_pool)))
                ws = [rng.uniform(0.2, 1.0) for _ in picks]
                tot = sum(ws)
                cur_coeffs = list(sub.get_face_model_coefficients(self.ch))
                weighted = []
                for pname, w in zip(picks, ws):
                    try:
                        c = self._preset_coeffs(pname)
                        if c and len(c) == len(cur_coeffs):
                            weighted.append((c, w))
                    except Exception:
                        pass
                if cur_coeffs and weighted:
                    # Blend ONLY PCA shape weights onto cur_coeffs so head height stays locked to the neck!
                    mix = _blend_patch_blend_pca(cur_coeffs, weighted)
                    if wild:
                        mix = _scale_patch_blend_pca(mix, rng, scale_lo=1.15, scale_hi=1.65, jitter=0.32)
                    sub.set_face_model_coefficients(self.ch, mix)
                    sub.commit_face_state(self.ch)
                    self.blend_weights = {p: round(w / tot * 100.0, 1) for p, w in zip(picks, ws)}
                    self.sculpt_values = {}
                    self.sculpt_eff = {}
                    self._update_face_frame()
                    self._classify_landmarks()
                if wild:
                    # Apply playful monster/fantasy sculpt twists (effective units in [-4..+4])
                    wild_sculpts = [
                        ('ears', 'helix_point', rng.uniform(1.2, 3.4)),
                        ('ears', 'size', rng.uniform(-1.2, 2.4)),
                        ('eyes', 'size', rng.uniform(0.6, 2.6)),
                        ('eyes', 'tilt', rng.uniform(-1.6, 2.0)),
                        ('nose', 'bridge_bump', rng.uniform(-2.0, 2.2)),
                        ('chin', 'tip_length', rng.uniform(-1.4, 2.2)),
                    ]
                    for reg, ctrl, val in wild_sculpts:
                        self._apply_sculpt_slider_sync(reg, ctrl, val, symmetry='both')

            if sc in ('skin', 'all'):
                self._set_progress('Randomizing skin tone...', 45)
                cur = self.ch.get_editor_property('skin_settings')
                sk = cur.get_editor_property('skin')
                sk.set_editor_property('u', round(rng.uniform(0.08, 0.92), 3))
                sk.set_editor_property('v', round(rng.uniform(0.10, 0.88), 3))
                sk.set_editor_property('roughness', round(rng.uniform(0.92, 1.12), 3))
                cur.set_editor_property('skin', sk)
                fr = cur.get_editor_property('freckles')
                fmask = rng.choice(['None', 'None', 'Type1', 'Type2', 'Type3'])
                fr.set_editor_property('mask', _enum_by_name(unreal.MetaHumanCharacterFrecklesMask, fmask, unreal.MetaHumanCharacterFrecklesMask.NONE))
                fr.set_editor_property('density', round(rng.uniform(0.2, 0.8), 3))
                fr.set_editor_property('strength', round(rng.uniform(0.15, 0.55), 3))
                cur.set_editor_property('freckles', fr)
                sub.commit_skin_settings(self.ch, cur)
                if wild:
                    fantasy_colors = ['#4e8c57', '#6c5fa7', '#a8343a', '#4a7f9c', '#88a84b', '#525b6e', '#c96f9f']
                    self.fantasy_tint = {
                        'enabled': True,
                        'color': rng.choice(fantasy_colors),
                        'intensity': round(rng.uniform(0.68, 0.96), 2),
                    }
                else:
                    self.fantasy_tint = {'enabled': False, 'color': '#ffffff', 'intensity': 0.65}
                self._apply_fantasy_skin_tint()

            if sc in ('eyes', 'all'):
                self._set_progress('Randomizing eyes...', 58)
                es = self.ch.get_editor_property('eyes_settings')
                sides = ('eye_left', 'eye_right')
                hetero = wild and rng.random() < 0.6
                eye_specs = []
                for _ in range(2 if hetero else 1):
                    if wild:
                        spec = {
                            'iris': {
                                'iris_pattern': f'Iris00{rng.randint(1, 9)}',
                                'primary_color_u': round(rng.uniform(0.0, 1.0), 3),
                                'primary_color_v': round(rng.uniform(0.0, 1.0), 3),
                                'global_saturation': round(rng.uniform(2.2, 3.8), 2),
                                'global_tint': rng.choice(['#ff3b30', '#38e8ff', '#a259ff', '#ffda3a', '#44ff88', '#ffffff']),
                                'limbal_ring_size': round(rng.uniform(0.62, 0.84), 3),
                                'limbal_ring_color': rng.choice(['#000000', '#330011', '#002244']),
                            },
                            'sclera': {
                                'use_custom_tint': rng.random() < 0.5,
                                'tint': rng.choice(['#121218', '#ffe8d6', '#e0f4ff', '#ffffff']),
                            },
                        }
                    else:
                        spec = {
                            'iris': {
                                'iris_pattern': f'Iris00{rng.randint(1, 9)}',
                                'primary_color_u': round(rng.uniform(0.10, 0.90), 3),
                                'primary_color_v': round(rng.uniform(0.15, 0.85), 3),
                                'secondary_color_u': round(rng.uniform(0.15, 0.85), 3),
                                'secondary_color_v': round(rng.uniform(0.20, 0.80), 3),
                                'global_saturation': round(rng.uniform(1.2, 2.3), 2),
                                'global_tint': '#ffffff',
                                'limbal_ring_size': round(rng.uniform(0.66, 0.78), 3),
                                'limbal_ring_color': '#181818',
                            },
                            'sclera': {'use_custom_tint': False, 'tint': '#ffffff'},
                        }
                    eye_specs.append(spec)
                for idx_s, sname in enumerate(sides):
                    e_obj = es.get_editor_property(sname)
                    self._apply_eye_dict_to_struct(e_obj, eye_specs[idx_s if hetero else 0])
                    es.set_editor_property(sname, e_obj)
                sub.commit_eyes_settings(self.ch, es)

            if sc == 'makeup' or (sc == 'all' and do_makeup):
                self._set_progress('Randomizing makeup...', 68)
                ms = self.ch.get_editor_property('makeup_settings')
                me = ms.get_editor_property('eyes')
                etype = rng.choice(['None', 'ThinLiner', 'SoftSmokey', 'CatEye', 'FullThinLiner', 'ClassicBar'])
                me.set_editor_property('type', _enum_by_name(unreal.MetaHumanCharacterEyeMakeupType, etype, unreal.MetaHumanCharacterEyeMakeupType.NONE))
                me.set_editor_property('opacity', round(rng.uniform(0.45, 0.85), 2))
                me.set_editor_property('primary_color', _linear_from_hex(rng.choice(['#1c1618', '#3c2520', '#2b1e36', '#162838'])))
                ms.set_editor_property('eyes', me)
                mb = ms.get_editor_property('blush')
                btype = rng.choice(['None', 'Angled', 'Apple', 'LowSweep', 'HighCurve'])
                mb.set_editor_property('type', _enum_by_name(unreal.MetaHumanCharacterBlushMakeupType, btype, unreal.MetaHumanCharacterBlushMakeupType.NONE))
                mb.set_editor_property('intensity', round(rng.uniform(0.18, 0.45), 2))
                ms.set_editor_property('blush', mb)
                ml = ms.get_editor_property('lips')
                ltype = rng.choice(['None', 'Natural', 'Hollywood', 'Cupid'])
                ml.set_editor_property('type', _enum_by_name(unreal.MetaHumanCharacterLipsMakeupType, ltype, unreal.MetaHumanCharacterLipsMakeupType.NONE))
                ml.set_editor_property('color', _linear_from_hex(rng.choice(['#a64b4b', '#8f2d38', '#b86c64', '#5c1f2e', '#c97b6d'])))
                ml.set_editor_property('opacity', round(rng.uniform(0.35, 0.78), 2))
                ml.set_editor_property('roughness', round(rng.uniform(0.28, 0.55), 2))
                ml.set_editor_property('metalness', 0.0)
                ms.set_editor_property('lips', ml)
                sub.commit_makeup_settings(self.ch, ms)
            elif sc == 'all' and not do_makeup:
                # Keep male human randomize clean unless Include Makeup was requested
                ms = self.ch.get_editor_property('makeup_settings')
                for part, enum_cls in (
                    ('eyes', unreal.MetaHumanCharacterEyeMakeupType),
                    ('blush', unreal.MetaHumanCharacterBlushMakeupType),
                    ('lips', unreal.MetaHumanCharacterLipsMakeupType),
                ):
                    try:
                        subp = ms.get_editor_property(part)
                        subp.set_editor_property('type', getattr(enum_cls, 'NONE'))
                        ms.set_editor_property(part, subp)
                    except Exception:
                        pass
                sub.commit_makeup_settings(self.ch, ms)

            if sc == 'teeth' or (wild and sc == 'all'):
                try:
                    hm = self.ch.get_editor_property('head_model_settings')
                    teeth = hm.get_editor_property('teeth')
                    if sc == 'teeth':
                        teeth.set_editor_property('tooth_length', round(rng.uniform(-0.35, 0.45), 2))
                        teeth.set_editor_property('tooth_spacing', round(rng.uniform(0.0, 0.35 if not wild else 0.75), 2))
                        teeth.set_editor_property('worn_down', round(rng.uniform(0.0, 0.40 if not wild else 0.85), 2))
                        teeth.set_editor_property('narrowness', round(rng.uniform(-0.35, 0.35), 2))
                        teeth.set_editor_property('variation', round(rng.uniform(0.0, 0.55 if not wild else 0.95), 2))
                        teeth.set_editor_property('polycanine', round(rng.uniform(0.55, 1.0) if wild else rng.uniform(0.0, 0.25), 2))
                        teeth.set_editor_property('receding_gums', round(rng.uniform(0.0, 0.35 if not wild else 0.75), 2))
                        teeth.set_editor_property('plaque_amount', round(rng.uniform(0.0, 0.15 if not wild else 0.65), 2))
                    else:
                        # Add vampire/monster fangs on wild total randomize!
                        teeth.set_editor_property('polycanine', round(rng.uniform(0.6, 1.0), 2))
                    hm.set_editor_property('teeth', teeth)
                    sub.commit_head_model_settings(self.ch, hm)
                except Exception:
                    pass

            if sc in ('hair', 'all') and self.grooms_catalog:
                self._set_progress('Randomizing hair & color...', 78)
                self.styling_hair = True
                hair_items = self.grooms_catalog.get('Hair') or []
                full_hair = [h for h in hair_items if not any(w in h['id'].lower() for w in ('buzz', 'shaved', 'bald'))]
                if full_hair:
                    hair_items = full_hair
                if keep_g and is_male:
                    short_med = [h for h in hair_items if h['id'].startswith(('WI_Hair_S_', 'WI_Hair_M_'))]
                    if short_med:
                        hair_items = short_med
                brow_items = self.grooms_catalog.get('Eyebrows') or []
                slots = {}
                if hair_items:
                    slots['Hair'] = rng.choice(hair_items)['id']
                if brow_items:
                    slots['Eyebrows'] = rng.choice(brow_items)['id']
                if keep_g and is_male:
                    beard_items = self.grooms_catalog.get('Beard') or []
                    if beard_items and rng.random() < 0.45:
                        slots['Beard'] = rng.choice(beard_items)['id']
                    else:
                        slots['Beard'] = 'None'
                elif keep_g and not is_male:
                    slots['Beard'] = 'None'
                    slots['Mustache'] = 'None'
                params = {
                    'Hair': {
                        'Melanin': round(rng.uniform(0.05, 0.95), 2),
                        'Redness': round(rng.uniform(0.0, 0.75), 2),
                        'Whiteness': round(rng.uniform(0.0, 0.35), 2),
                        'Roughness': round(rng.uniform(0.30, 0.65), 2),
                        'Lightness': round(rng.uniform(0.25, 0.75), 2),
                        'bUseOmbre': False,
                        'bUseHighlights': False,
                    }
                }
                if wild:
                    dye_hex = rng.choice(['#ff2e97', '#26e0ff', '#8b3dff', '#36e06b', '#ff8c1a', '#ff2244'])
                    accent_hex = rng.choice(['#ffffff', '#ffe066', '#66f7ff', '#ff77cc', '#aaff66'])
                    params['Hair'].update({
                        'Melanin': round(rng.uniform(0.02, 0.25), 2),
                        'Lightness': round(rng.uniform(0.55, 0.90), 2),
                        'DyeColor': dye_hex,
                        'bUseOmbre': rng.random() < 0.65,
                        'OmbreColor': accent_hex,
                        'OmbreIntensity': round(rng.uniform(0.45, 0.95), 2),
                        'bUseHighlights': rng.random() < 0.65,
                        'HighlightsColor': accent_hex,
                        'HighlightsIntensity': round(rng.uniform(0.45, 0.95), 2),
                    })
                self._apply_grooms_sync({'slots': slots, 'params': params})
                need_groom_settle = True

            self.dirty = True
            if need_groom_settle:
                for _ in range(3):
                    yield
                self._post_assembly_sync(force_groom_dirty=True, sync_seam=True)
                self._update_face_frame()
                self._apply_lights_inplace()
                yield from self.capture_frame_now(warmup_ticks=3, settle_sec=0.9, draft=False, reinit_grooms=True)
                self.schedule_refine((2.0,))
            else:
                self._post_assembly_sync(force_groom_dirty=False, sync_seam=(sc in ('body', 'all')))
                self._update_face_frame()
                self._apply_lights_inplace()
                yield from self.capture_frame_now(warmup_ticks=3, draft=False)
        finally:
            self.styling_hair = False
            self._set_progress('Ready', 100)

    # ---------------- Full Studio Photo Mode ----------------

    def _get_actor_meshes(self, actor):
        if actor is None:
            return None, None
        try:
            comps = list(actor.get_components_by_class(unreal.SkeletalMeshComponent))
        except Exception:
            return None, None
        face = next((c for c in comps if c.get_name().lower().startswith('face')), None)
        body = next((c for c in comps if c.get_name().lower().startswith('body')), None)
        return face, body

    def _get_actor_head_pos(self, actor):
        face, _body = self._get_actor_meshes(actor)
        if face is not None:
            for sock in ('FACIAL_L_Eye', 'head'):
                try:
                    p = face.get_socket_location(sock)
                    if p is not None and (abs(p.x) + abs(p.y) + abs(p.z)) > 1.0:
                        return p
                except Exception:
                    pass
        if actor is not None:
            try:
                loc = actor.get_actor_location()
                return unreal.Vector(loc.x, loc.y, loc.z + 158.0)
            except Exception:
                pass
        return unreal.Vector(self.eyes_pos.x, self.eyes_pos.y, self.eyes_pos.z)

    def _apply_fantasy_skin_tint_to_actor(self, actor, ft):
        if actor is None or not isinstance(ft, dict):
            return
        enabled = bool(ft.get('enabled', False))
        color_hex = str(ft.get('color') or '#ffffff').strip()
        intensity = _clamp(ft.get('intensity', 0.65), 0.0, 1.0)
        if (not enabled) or intensity <= 0.001 or color_hex.lower() in ('#ffffff', '#fff'):
            lc = unreal.LinearColor(1.0, 1.0, 1.0, 1.0)
        else:
            target = _linear_from_hex(color_hex)
            mr = _clamp(max(0.02, float(target.r)) / 0.45, 0.04, 2.4)
            mg = _clamp(max(0.02, float(target.g)) / 0.25, 0.04, 2.4)
            mb = _clamp(max(0.02, float(target.b)) / 0.16, 0.04, 2.4)
            lc = unreal.LinearColor(mr ** intensity, mg ** intensity, mb ** intensity, 1.0)
        face, body = self._get_actor_meshes(actor)
        for comp in (face, body):
            if comp is None:
                continue
            try:
                n_mats = comp.get_num_materials()
            except Exception:
                continue
            for mi in range(n_mats):
                try:
                    mid = comp.get_material(mi)
                    if mid is None or not hasattr(mid, 'set_vector_parameter_value'):
                        continue
                    if 'skin' not in str(mid.get_name()).lower():
                        continue
                    mid.set_vector_parameter_value('Basecolor Global Multiply', lc)
                except Exception:
                    pass

    def _make_photo_mid(self, mat_path):
        mat = None
        try:
            mat = unreal.load_asset(mat_path)
        except Exception:
            mat = None
        if mat is None:
            try:
                mat = unreal.load_asset(PHOTO_BASIC_MAT_PATH)
            except Exception:
                mat = None
        if mat is None:
            return None
        try:
            return unreal.MaterialLibrary.create_dynamic_material_instance(_world(), mat)
        except Exception:
            return None

    def _set_mid_color_any(self, mid, hex_str, param_names=('BaseColor', 'EmissiveColor', 'Color')):
        if mid is None:
            return
        lc = _linear_from_hex(hex_str)
        for p in param_names:
            try:
                mid.set_vector_parameter_value(p, lc)
            except Exception:
                pass

    def _ensure_photo_stage_actors(self):
        """Lazily spawn 360-degree two-sided studio cyclorama dome & floor plane (hidden in Edit Mode)."""
        if self._photo_stage_actors['dome'] is not None:
            return
        stage_origin = unreal.Vector(0.0, 0.0, 0.0)
        if self.actor is not None:
            try:
                loc = self.actor.get_actor_location()
                stage_origin = unreal.Vector(loc.x, loc.y, 0.0)
            except Exception:
                pass

        backdrop_mat_path = '/Game/Materials/M_PhotoBackdrop'

        # 1. 360-degree two-sided surround studio dome (visible from every freecam angle)
        try:
            dome = _eas().spawn_actor_from_class(
                unreal.StaticMeshActor,
                unreal.Vector(stage_origin.x, stage_origin.y, 120.0),
                unreal.Rotator(roll=0.0, pitch=0.0, yaw=0.0),
            )
            dome.set_actor_label('photo_backdrop_dome')
            mesh = unreal.load_asset('/Engine/BasicShapes/Sphere')
            smc = dome.static_mesh_component
            smc.set_editor_property('mobility', unreal.ComponentMobility.MOVABLE)
            if mesh is not None:
                smc.set_static_mesh(mesh)
            smc.set_cast_shadow(False)
            smc.set_collision_enabled(unreal.CollisionEnabled.NO_COLLISION)
            try:
                smc.set_editor_property('receives_decals', False)
            except Exception:
                pass
            dome.set_actor_scale3d(unreal.Vector(9.5, 9.5, 9.5))
            self._photo_stage_actors['dome'] = dome
            self._photo_stage_mids['dome_plane'] = self._make_photo_mid(backdrop_mat_path)
            self._photo_stage_mids['dome_glow'] = self._photo_stage_mids['dome_plane']
        except Exception as exc:
            _log(f'Photo backdrop dome setup note: {exc}')

        # 2. Studio floor plane at z=0
        try:
            floor = _eas().spawn_actor_from_class(
                unreal.StaticMeshActor,
                unreal.Vector(stage_origin.x, stage_origin.y, 0.0),
                unreal.Rotator(roll=0.0, pitch=0.0, yaw=0.0),
            )
            floor.set_actor_label('photo_backdrop_floor')
            pmesh = unreal.load_asset('/Engine/BasicShapes/Plane')
            smc = floor.static_mesh_component
            smc.set_editor_property('mobility', unreal.ComponentMobility.MOVABLE)
            if pmesh is not None:
                smc.set_static_mesh(pmesh)
            smc.set_cast_shadow(False)
            smc.set_collision_enabled(unreal.CollisionEnabled.NO_COLLISION)
            try:
                smc.set_editor_property('receives_decals', False)
            except Exception:
                pass
            floor.set_actor_scale3d(unreal.Vector(14.0, 14.0, 1.0))
            self._photo_stage_actors['floor'] = floor
            self._photo_stage_mids['floor_plane'] = self._make_photo_mid(backdrop_mat_path)
            self._photo_stage_mids['floor_glow'] = self._photo_stage_mids['floor_plane']
        except Exception as exc:
            _log(f'Photo floor setup note: {exc}')

        self._photo_stage_actors['glow'] = None
        self._set_photo_stage_visible(False)

    def _set_photo_stage_visible(self, visible):
        vis = bool(visible)
        for act in self._photo_stage_actors.values():
            if act is None:
                continue
            try:
                act.set_actor_hidden_in_game(not vis)
                if hasattr(act, 'static_mesh_component') and act.static_mesh_component is not None:
                    act.static_mesh_component.set_visibility(vis)
            except Exception:
                pass

    def _apply_edit_studio_backdrop_sync(self):
        """Show seamless dark-charcoal studio backdrop in Edit Mode matching #13161d (no harsh black void)."""
        self._ensure_photo_stage_actors()
        dome = self._photo_stage_actors.get('dome')
        floor = self._photo_stage_actors.get('floor')
        dm = self._photo_stage_mids.get('dome_plane')
        fm = self._photo_stage_mids.get('floor_plane')
        if dome is not None and dm is not None:
            try:
                self._set_mid_color_any(dm, '#13161d', ('BaseColor', 'Color'))
                self._set_mid_color_any(dm, '#1c212e', ('EmissiveColor',))
                dm.set_scalar_parameter_value('EmissiveStrength', 0.22)
                dm.set_scalar_parameter_value('Metallic', 0.02)
                dm.set_scalar_parameter_value('Roughness', 0.94)
                dome.static_mesh_component.set_material(0, dm)
                dome.set_actor_hidden_in_game(False)
                dome.static_mesh_component.set_visibility(True)
            except Exception:
                pass
        if floor is not None and fm is not None:
            try:
                self._set_mid_color_any(fm, '#10131a', ('BaseColor', 'Color'))
                self._set_mid_color_any(fm, '#141822', ('EmissiveColor',))
                fm.set_scalar_parameter_value('EmissiveStrength', 0.08)
                fm.set_scalar_parameter_value('Metallic', 0.04)
                fm.set_scalar_parameter_value('Roughness', 0.90)
                floor.static_mesh_component.set_material(0, fm)
                floor.set_actor_hidden_in_game(False)
                floor.static_mesh_component.set_visibility(True)
            except Exception:
                pass

    def _apply_photo_backdrop_sync(self, force_visible=False, preset_override=None):
        self._ensure_photo_stage_actors()
        pid = preset_override or self.photo_backdrop.get('preset', 'dark_studio')
        meta = PHOTO_BACKDROPS.get(pid, PHOTO_BACKDROPS['dark_studio'])
        unlit = bool(meta.get('unlit', False))
        show_stage = bool(self.photo_mode or force_visible)
        glow_amt = _clamp(self.photo_backdrop.get('glow', meta['glow']), 0.0, 2.0)
        floor_gloss = _clamp(self.photo_backdrop.get('floor_gloss', meta['floor_gloss']), 0.0, 1.0)
        if pid == 'custom':
            base_col = str(self.photo_backdrop.get('custom_color') or meta['base_color'])
            floor_col = base_col
            glow_col = base_col
        else:
            base_col = meta['base_color']
            floor_col = meta['floor_color']
            glow_col = meta['glow_color']

        roughness = _clamp(1.0 - floor_gloss * 0.85, 0.08, 0.96)
        metallic = _clamp(0.04 + floor_gloss * 0.24, 0.0, 0.5)

        dome = self._photo_stage_actors.get('dome')
        floor = self._photo_stage_actors.get('floor')
        dm = self._photo_stage_mids.get('dome_plane')
        fm = self._photo_stage_mids.get('floor_plane')

        if unlit:
            # Pure even unlit chroma-key Green Screen / Transparent cutout across 360-deg dome & floor
            for act, mid in ((dome, dm), (floor, fm)):
                if act is not None and mid is not None:
                    try:
                        self._set_mid_color_any(mid, '#000000', ('BaseColor',))
                        self._set_mid_color_any(mid, base_col, ('EmissiveColor', 'Color'))
                        mid.set_scalar_parameter_value('EmissiveStrength', max(0.92, float(glow_amt)))
                        mid.set_scalar_parameter_value('Metallic', 0.0)
                        mid.set_scalar_parameter_value('Roughness', 1.0)
                        act.static_mesh_component.set_material(0, mid)
                        act.set_actor_hidden_in_game(not show_stage)
                        act.static_mesh_component.set_visibility(show_stage)
                    except Exception:
                        pass
        else:
            # Lit studio dome with soft controlled ambient emissive glow so backdrop is never black void
            dome_em_strength = _clamp(0.16 + glow_amt * 0.48, 0.08, 1.45)
            floor_em_strength = _clamp(0.06 + glow_amt * 0.14, 0.02, 0.45)
            if pid == 'white_studio':
                dome_em_strength = _clamp(0.55 + glow_amt * 0.45, 0.35, 1.35)
                floor_em_strength = _clamp(0.32 + glow_amt * 0.22, 0.18, 0.75)
            elif pid in ('warm_cream', 'pastel_rose'):
                dome_em_strength = _clamp(0.36 + glow_amt * 0.35, 0.20, 1.15)
                floor_em_strength = _clamp(0.18 + glow_amt * 0.16, 0.10, 0.55)
            elif pid == 'neon_cyber':
                dome_em_strength = _clamp(0.28 + glow_amt * 0.32, 0.14, 1.10)
                floor_em_strength = _clamp(0.08 + glow_amt * 0.10, 0.03, 0.30)

            if dome is not None and dm is not None:
                try:
                    self._set_mid_color_any(dm, base_col, ('BaseColor', 'Color'))
                    self._set_mid_color_any(dm, glow_col, ('EmissiveColor',))
                    dm.set_scalar_parameter_value('EmissiveStrength', float(dome_em_strength))
                    dm.set_scalar_parameter_value('Metallic', 0.04)
                    dm.set_scalar_parameter_value('Roughness', 0.90)
                    dome.static_mesh_component.set_material(0, dm)
                    dome.set_actor_hidden_in_game(not show_stage)
                    dome.static_mesh_component.set_visibility(show_stage)
                except Exception:
                    pass
            if floor is not None and fm is not None:
                try:
                    self._set_mid_color_any(fm, floor_col, ('BaseColor', 'Color'))
                    self._set_mid_color_any(fm, floor_col, ('EmissiveColor',))
                    fm.set_scalar_parameter_value('EmissiveStrength', float(floor_em_strength))
                    fm.set_scalar_parameter_value('Metallic', float(metallic))
                    fm.set_scalar_parameter_value('Roughness', float(roughness))
                    floor.static_mesh_component.set_material(0, fm)
                    floor.set_actor_hidden_in_game(not show_stage)
                    floor.static_mesh_component.set_visibility(show_stage)
                except Exception:
                    pass

    def _apply_photo_lights_inplace(self):
        self._ensure_lights()
        pl = self.photo_lighting
        t = self._photo_cast_centroid()
        f, s = self.fwd, self.side
        up = unreal.Vector(0, 0, 1)

        yaw_r = math.radians(float(pl.get('key_yaw', 38.0)))
        pitch_r = math.radians(float(pl.get('key_pitch', 28.0)))
        key_dir = ((f * math.cos(yaw_r) + s * math.sin(yaw_r)) * math.cos(pitch_r) + up * math.sin(pitch_r)).normal()
        key_pos = t + key_dir * 185.0

        fill_yaw = yaw_r - math.radians(82.0 if float(pl.get('key_yaw', 38.0)) >= 0 else -82.0)
        fill_dir = (f * math.cos(fill_yaw) + s * math.sin(fill_yaw) + up * 0.14).normal()
        fill_pos = t + fill_dir * 190.0

        rim_yaw = yaw_r + math.radians(150.0)
        rim_dir = (f * math.cos(rim_yaw) + s * math.sin(rim_yaw) + up * 0.58).normal()
        rim_pos = t + rim_dir * 165.0

        key_rgb = _rgb_tuple_from_hex(pl.get('key_color', '#ffffff'))
        warmth = float(pl.get('key_warmth', 0.0))
        if abs(warmth) > 0.01 and str(pl.get('key_color', '#ffffff')).lower() in ('#ffffff', '#fff'):
            key_rgb = _warmth_to_rgb(warmth)
        fill_rgb = _rgb_tuple_from_hex(pl.get('fill_color', '#ebf4ff'))
        rim_rgb = _rgb_tuple_from_hex(pl.get('rim_color', '#f5faff'))

        pmeta = PHOTO_LIGHT_PRESETS.get(pl.get('preset', 'studio'), PHOTO_LIGHT_PRESETS['studio'])
        self._update_rect_inplace(
            self.light_actors['key'], key_pos, t,
            float(pl.get('key_intensity', 9.5)), float(pmeta.get('key_size', 90.0)), key_rgb,
        )
        self._update_rect_inplace(
            self.light_actors['fill'], fill_pos, t,
            float(pl.get('fill_intensity', 2.8)), float(pmeta.get('fill_size', 125.0)), fill_rgb,
        )
        self._update_rect_inplace(
            self.light_actors['rim'], rim_pos, t,
            float(pl.get('rim_intensity', 7.5)), float(pmeta.get('rim_size', 55.0)), rim_rgb,
        )
        if self.light_actors['sky'] is not None:
            self.light_actors['sky'].light_component.set_editor_property(
                'intensity', float(_clamp(pl.get('sky_intensity', 0.14), 0.0, 2.0))
            )

    def _photo_cast_centroid(self):
        pts = []
        for m in self.photo_cast:
            if not m.get('visible', True):
                continue
            act = self._get_cast_actor(m['id'])
            if act is not None:
                pts.append(self._get_actor_head_pos(act) - unreal.Vector(0, 0, 12.0))
        if not pts:
            return self.eyes_pos - unreal.Vector(0, 0, 12.0)
        sx = sum(p.x for p in pts) / len(pts)
        sy = sum(p.y for p in pts) / len(pts)
        sz = sum(p.z for p in pts) / len(pts)
        return unreal.Vector(sx, sy, sz)

    def _compute_photo_focus_distance(self):
        if not self.photo_cam.get('dof_auto_focus', True):
            return float(_clamp(self.photo_cam.get('dof_focus', 145.0), 20.0, 1000.0))
        head_p = self._get_actor_head_pos(self.actor)
        p = self.photo_cam['pos']
        cpos = unreal.Vector(float(p[0]), float(p[1]), float(p[2]))
        dist = max(20.0, float((head_p - cpos).length()))
        self.photo_cam['dof_focus'] = round(dist, 1)
        return dist

    def _sync_photo_cam_angles_from_vectors(self):
        p = self.photo_cam['pos']
        t = self.photo_cam['target']
        off = unreal.Vector(p[0] - t[0], p[1] - t[1], p[2] - t[2])
        dist = max(1e-3, off.length())
        azim = math.degrees(math.atan2(off.dot(self.side), off.dot(self.fwd)))
        elev = math.degrees(math.asin(_clamp(off.z / dist, -0.999, 0.999)))
        self.photo_cam['yaw'] = round(azim, 2)
        self.photo_cam['pitch'] = round(elev, 2)

    def _apply_photo_camera_preset(self, preset_name):
        p = str(preset_name or 'waist_up').strip().lower()
        head = self._get_actor_head_pos(self.actor)
        centroid = self._photo_cast_centroid()
        # (target, desired_half_height_cm, azim_deg, elev_deg, base_dist_cm, max_hfov_deg)
        # Uses aspect-aware vertical framing so 16:9 and 21:9 NEVER chop off the top of the head/hair!
        presets = {
            'portrait': (head - unreal.Vector(0, 0, 2.0), 27.0, 0.0, -2.0, 82.0, 42.0),
            'waist_up': (head - unreal.Vector(0, 0, 22.0), 48.0, 10.0, -2.0, 148.0, 46.0),
            'full_body': (head - unreal.Vector(0, 0, 72.0), 104.0, 8.0, 0.0, 285.0, 52.0),
            'hero_low': (head - unreal.Vector(0, 0, 42.0), 74.0, -24.0, -16.0, 220.0, 48.0),
            'side_profile': (head - unreal.Vector(0, 0, 2.0), 28.0, 82.0, -1.0, 92.0, 42.0),
            'group_wide': (centroid - unreal.Vector(0, 0, 32.0), 76.0, 0.0, 2.0, 290.0, 56.0),
        }
        if p == 'reset':
            p = 'group_wide' if len(self.photo_cast) > 1 else 'waist_up'
        tgt, half_h, azim_d, elev_d, base_dist, max_hfov = presets.get(p, presets['waist_up'])

        ar = PHOTO_ASPECT_RATIOS.get(self.photo_aspect, 16.0 / 9.0)
        # Compute actual cast horizontal spread so 2, 3, or 4 characters NEVER clip at frame edges!
        half_w_needed = 0.0
        if p == 'group_wide' and len(self.photo_cast) >= 2:
            xs = [float(m.get('x', 0.0)) for m in self.photo_cast]
            spread = (max(xs) - min(xs)) if xs else 0.0
            half_w_needed = spread * 0.5 + 52.0
            if len(self.photo_cast) > 2:
                half_h = max(half_h, 86.0)
        # UE SceneCapture2D fov_angle is HORIZONTAL FOV -> tan(vFOV/2) = tan(hFOV/2) / ar
        tan_v_needed = half_h / max(40.0, base_dist)
        tan_h_needed = max(tan_v_needed * ar, half_w_needed / max(40.0, base_dist))
        hfov_needed = math.degrees(2.0 * math.atan(tan_h_needed))
        fov = _clamp(hfov_needed, 22.0, max_hfov)
        # Preserve BOTH full vertical headroom AND full horizontal squad width!
        tan_h_actual = math.tan(math.radians(fov) * 0.5)
        tan_v_actual = tan_h_actual / max(0.25, ar)
        dist = max(base_dist, half_h / max(1e-4, tan_v_actual), half_w_needed / max(1e-4, tan_h_actual))

        az = math.radians(azim_d)
        el = math.radians(elev_d)
        horiz = self.fwd * math.cos(az) + self.side * math.sin(az)
        off = (horiz * math.cos(el) + unreal.Vector(0, 0, math.sin(el))) * dist
        pos = tgt + off
        self.photo_cam['pos'] = [round(pos.x, 2), round(pos.y, 2), round(pos.z, 2)]
        self.photo_cam['target'] = [round(tgt.x, 2), round(tgt.y, 2), round(tgt.z, 2)]
        self.photo_cam['yaw'] = round(azim_d, 2)
        self.photo_cam['pitch'] = round(elev_d, 2)
        self.photo_cam['roll'] = 0.0
        self.photo_cam['fov'] = round(float(fov), 1)
        self.photo_cam['preset'] = p

    def _position_photo_camera(self):
        if not self.cap:
            return
        p = self.photo_cam['pos']
        t = self.photo_cam['target']
        pos = unreal.Vector(float(p[0]), float(p[1]), float(p[2]))
        tgt = unreal.Vector(float(t[0]), float(t[1]), float(t[2]))
        rot = unreal.MathLibrary.find_look_at_rotation(pos, tgt)
        roll = float(_clamp(self.photo_cam.get('roll', 0.0), -45.0, 45.0))
        rot = unreal.Rotator(roll=rot.roll + roll, pitch=rot.pitch, yaw=rot.yaw)
        self.cap.set_actor_location_and_rotation(pos, rot, False, True)
        cc = self.cap.capture_component2d
        cc.set_editor_property('fov_angle', float(_clamp(self.photo_cam.get('fov', 32.0), 18.0, 90.0)))
        cc.set_editor_property('camera_cut_this_frame', True)
        self._sync_overlay_shader_params(pos, rot, self.photo_lighting)
        if self.photo_cam.get('dof_enabled') and self.photo_cam.get('dof_auto_focus', True):
            self._apply_capture_post_process_and_flags()

    def _update_photo_camera_math(self, spec):
        """Pure 3D freecam & orbit camera updater (testable without UE capture)."""
        if spec.get('reset'):
            self._apply_photo_camera_preset('reset')
        elif spec.get('preset'):
            self._apply_photo_camera_preset(spec['preset'])

        p = self.photo_cam['pos']
        t = self.photo_cam['target']
        pos = unreal.Vector(float(p[0]), float(p[1]), float(p[2]))
        tgt = unreal.Vector(float(t[0]), float(t[1]), float(t[2]))
        up = unreal.Vector(0.0, 0.0, 1.0)

        if isinstance(spec.get('target'), (list, tuple)) and len(spec['target']) == 3:
            tgt = unreal.Vector(float(spec['target'][0]), float(spec['target'][1]), float(spec['target'][2]))

        if isinstance(spec.get('pos'), (list, tuple)) and len(spec['pos']) == 3:
            pos = unreal.Vector(float(spec['pos'][0]), float(spec['pos'][1]), float(spec['pos'][2]))

        # Orbit delta (mouse left-drag)
        od = spec.get('orbit_delta')
        if isinstance(od, dict):
            off = pos - tgt
            dist = max(18.0, off.length())
            az = math.atan2(off.dot(self.side), off.dot(self.fwd)) + math.radians(float(od.get('dyaw', 0.0)))
            el = math.asin(_clamp(off.z / dist, -0.999, 0.999)) + math.radians(float(od.get('dpitch', 0.0)))
            el = _clamp(el, math.radians(-82.0), math.radians(82.0))
            horiz = self.fwd * math.cos(az) + self.side * math.sin(az)
            pos = tgt + (horiz * math.cos(el) + up * math.sin(el)) * dist
            self.photo_cam['preset'] = 'custom'

        # Explicit yaw/pitch orbit angles (when not combined with orbit_delta)
        elif ('yaw' in spec or 'pitch' in spec) and not spec.get('preset') and not spec.get('reset'):
            off = pos - tgt
            dist = max(18.0, off.length())
            az = math.radians(float(spec.get('yaw', self.photo_cam['yaw'])))
            el = math.radians(_clamp(float(spec.get('pitch', self.photo_cam['pitch'])), -82.0, 82.0))
            horiz = self.fwd * math.cos(az) + self.side * math.sin(az)
            pos = tgt + (horiz * math.cos(el) + up * math.sin(el)) * dist
            self.photo_cam['preset'] = 'custom'

        # Compute live camera orthonormal basis for pan & WASD free-fly
        cam_fwd = (tgt - pos).normal()
        cam_right = _vec_cross(up, cam_fwd)
        if cam_right.length() < 1e-4:
            cam_right = self.side
        else:
            cam_right = cam_right.normal()
        cam_up = _vec_cross(cam_fwd, cam_right).normal()

        # Pan delta (right-drag / shift-drag)
        pd = spec.get('pan_delta')
        if isinstance(pd, dict):
            dx = float(pd.get('dx', 0.0))
            dy = float(pd.get('dy', 0.0))
            delta = cam_right * (-dx) + cam_up * dy
            pos = pos + delta
            tgt = tgt + delta
            self.photo_cam['preset'] = 'custom'

        # Zoom delta (mouse wheel)
        if 'zoom_delta' in spec and spec['zoom_delta'] is not None:
            off = pos - tgt
            dist = _clamp(off.length() + float(spec['zoom_delta']), 18.0, 650.0)
            pos = tgt + off.normal() * dist
            self.photo_cam['preset'] = 'custom'

        # WASD + Q/E Free-Fly movement
        mv = spec.get('move')
        if isinstance(mv, dict):
            df = float(mv.get('forward', 0.0))
            dr = float(mv.get('right', 0.0))
            du = float(mv.get('up', 0.0))
            delta = cam_fwd * df + cam_right * dr + up * du
            pos = pos + delta
            tgt = tgt + delta
            self.photo_cam['preset'] = 'custom'

        self.photo_cam['pos'] = [round(pos.x, 2), round(pos.y, 2), round(pos.z, 2)]
        self.photo_cam['target'] = [round(tgt.x, 2), round(tgt.y, 2), round(tgt.z, 2)]
        self._sync_photo_cam_angles_from_vectors()

        if 'roll' in spec and spec['roll'] is not None:
            self.photo_cam['roll'] = round(_clamp(float(spec['roll']), -45.0, 45.0), 2)
        if 'fov' in spec and spec['fov'] is not None:
            self.photo_cam['fov'] = round(_clamp(float(spec['fov']), 18.0, 90.0), 2)
        if 'dof_enabled' in spec and spec['dof_enabled'] is not None:
            self.photo_cam['dof_enabled'] = bool(spec['dof_enabled'])
        if 'dof_fstop' in spec and spec['dof_fstop'] is not None:
            self.photo_cam['dof_fstop'] = round(_clamp(float(spec['dof_fstop']), 1.4, 16.0), 2)
        if 'dof_auto_focus' in spec and spec['dof_auto_focus'] is not None:
            self.photo_cam['dof_auto_focus'] = bool(spec['dof_auto_focus'])
        raw_focus = spec.get('dof_focus', spec.get('dof_focal_distance'))
        if raw_focus is not None:
            self.photo_cam['dof_focus'] = round(_clamp(float(raw_focus), 30.0, 600.0), 1)
            if 'dof_auto_focus' not in spec:
                self.photo_cam['dof_auto_focus'] = False

    def _get_cast_actor(self, cid):
        if cid == 'main':
            return self.actor
        h = self._photo_costar_handles.get(cid)
        return h.get('actor') if isinstance(h, dict) else None

    def _load_pose_anim(self, pose_id):
        if pose_id in self._pose_cache:
            return self._pose_cache[pose_id]
        meta = PHOTO_POSE_MAP.get(pose_id)
        if not meta:
            return None
        try:
            seq = unreal.load_asset(meta['asset'])
            if seq is not None:
                self._pose_cache[pose_id] = seq
                return seq
        except Exception as exc:
            _log(f'Pose anim load note ({pose_id}): {exc}')
        return None

    def _ensure_cloth_skin_weights(self, actor):
        """Ensure preview ChaosOutfitAsset has real skeletal skin weights transferred so sleeves & collar follow poses seamlessly."""
        if actor is None:
            return
        _face, body = self._get_actor_meshes(actor)
        if body is None:
            return
        dbl = getattr(unreal, 'DataflowBlueprintLibrary', None)
        try:
            comps = list(actor.get_components_by_class(unreal.ActorComponent))
        except Exception:
            return
        for cl in comps:
            if cl is None or 'cloth' not in type(cl).__name__.lower():
                continue
            try:
                asset = cl.get_asset() if hasattr(cl, 'get_asset') else None
                asset_key = None
                if asset is not None:
                    try:
                        asset_key = str(asset.get_path_name())
                    except Exception:
                        asset_key = str(asset)
                if asset is not None and asset_key not in self._skinned_outfit_ids:
                    skinned_ok = False
                    if dbl is not None and hasattr(dbl, 'override_dataflow_variable_bool'):
                        try:
                            dbl.override_dataflow_variable_bool(asset, 'TransferSkinWeights', True)
                            dbl.override_dataflow_variable_bool(asset, 'GenerateLOD0Only', True)
                            dbl.override_dataflow_variable_bool(asset, 'StripSimMesh', True)
                            dbl.regenerate_asset_from_dataflow(asset)
                            skinned_ok = True
                        except Exception as exc:
                            _log(f'Outfit Dataflow TransferSkinWeights note: {exc}')
                    if not skinned_ok:
                        ca = unreal.load_asset('/MetaHumanCharacter/Optional/Clothing/DefaultGarment/ClothAssets/CA_DG_bodyShapeA')
                        if ca is not None and hasattr(cl, 'set_asset'):
                            cl.set_asset(ca)
                            asset = ca
                            try:
                                asset_key = str(asset.get_path_name())
                            except Exception:
                                asset_key = str(asset)
                    self._skinned_outfit_ids.add(asset_key)
                if hasattr(cl, 'set_enable_simulation'):
                    cl.set_enable_simulation(False)
                if hasattr(cl, 'set_simulate_in_editor'):
                    cl.set_simulate_in_editor(False)
                if hasattr(cl, 'set_leader_pose_component'):
                    cl.set_leader_pose_component(body, True)
            except Exception as exc:
                _log(f'Cloth skin-weight setup note: {exc}')

    def _ensure_photo_driver_sync(self, cid, actor):
        """Return (driver_actor, driver_skel_comp, retarget_comp) for Photo Mode retargeted posing."""
        if actor is None:
            return None, None, None
        face, body = self._get_actor_meshes(actor)
        if body is None:
            return None, None, None
        rc = None
        try:
            for c in actor.get_components_by_class(unreal.ActorComponent):
                if c is not None and 'retarget' in type(c).__name__.lower():
                    rc = c
                    break
        except Exception:
            rc = None
        if rc is None:
            return None, None, None

        if self._skm_body_template is None:
            self._skm_body_template = unreal.load_asset('/MetaHumanCharacter/Body/IdentityTemplate/SKM_Body.SKM_Body')
        if self._ik_retargeter is None:
            self._ik_retargeter = unreal.load_asset('/MetaHumanCharacter/Animation/Retargeting/RTG_MH_IKRig.RTG_MH_IKRig')
        if self._body_pp_cls is None:
            self._body_pp_cls = unreal.load_class(None, '/MetaHumanCharacter/Body/ABP_Body_PostProcess.ABP_Body_PostProcess_C')

        rec = self._photo_drivers.get(cid)
        drv = rec.get('driver') if isinstance(rec, dict) else None
        dcomp = rec.get('dcomp') if isinstance(rec, dict) else None
        wired_actor = rec.get('actor') if isinstance(rec, dict) else None

        if drv is None or dcomp is None or wired_actor is not actor:
            self._destroy_photo_driver_sync(cid)
            if self._skm_body_template is None or self._ik_retargeter is None:
                return None, None, None
            drv = _eas().spawn_actor_from_class(
                unreal.SkeletalMeshActor, unreal.Vector(0.0, 0.0, -500.0), unreal.Rotator(0.0, 0.0, 0.0)
            )
            dcomp = drv.skeletal_mesh_component
            dcomp.set_skeletal_mesh(self._skm_body_template)
            dcomp.set_hidden_in_game(True)
            dcomp.set_visibility(False)
            dcomp.set_editor_property(
                'visibility_based_anim_tick_option',
                unreal.VisibilityBasedAnimTickOption.ALWAYS_TICK_POSE_AND_REFRESH_BONES,
            )
            dcomp.set_update_animation_in_editor(True)
            dcomp.set_enable_animation(True)

            body.override_animation_data(None, is_looping=False, is_playing=False, position=0.0)
            body.set_animation_mode(unreal.AnimationMode.ANIMATION_BLUEPRINT)
            if self._body_pp_cls is not None:
                body.set_override_post_process_anim_bp(self._body_pp_cls)
            body.set_update_animation_in_editor(True)
            body.set_enable_animation(True)

            if face is not None:
                self._ensure_face_riglogic(face)

            rc.set_source_performer_mesh(dcomp)
            rc.set_retarget_asset(self._ik_retargeter)
            rc.set_controlled_mesh(body)
            self._photo_drivers[cid] = {'driver': drv, 'dcomp': dcomp, 'actor': actor, 'rc': rc}
        return drv, dcomp, rc

    def _destroy_photo_driver_sync(self, cid):
        rec = self._photo_drivers.pop(cid, None)
        if not isinstance(rec, dict):
            return
        act = rec.get('actor')
        rc = rec.get('rc')
        drv = rec.get('driver')
        if rc is not None:
            try:
                rc.set_force_meshes_follow_leader(False)
                rc.set_source_performer_mesh(None)
                rc.set_retarget_asset(None)
                rc.set_controlled_mesh(None)
            except Exception:
                pass
        if act is not None:
            face, body = self._get_actor_meshes(act)
            if face is not None:
                try:
                    face.set_leader_pose_component(None)
                except Exception:
                    pass
            if body is not None:
                try:
                    body.set_anim_instance_class(None)
                    body.override_animation_data(None, is_looping=False, is_playing=False, position=0.0)
                    body.set_animation_mode(unreal.AnimationMode.ANIMATION_BLUEPRINT)
                except Exception:
                    pass
        if drv is not None:
            try:
                _eas().destroy_actor(drv)
            except Exception:
                pass

    def _pulse_photo_pose_ticks_gen(self, ticks=10):
        """Pulse Editor viewport briefly so RetargetComponent, skinned cloth, and HairStrands ManualSkinCache evaluate synchronously."""
        les = None
        try:
            les = unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)
            if les is not None:
                les.editor_set_viewport_realtime(True)
                if hasattr(les, 'editor_invalidate_viewports'):
                    les.editor_invalidate_viewports()
        except Exception:
            les = None
        try:
            for _ in range(max(4, int(ticks))):
                yield
        finally:
            if les is not None:
                try:
                    les.editor_set_viewport_realtime(False)
                except Exception:
                    pass
        yield

    def _apply_cast_member_sync(self, member):
        actor = self._get_cast_actor(member['id'])
        if actor is None:
            return
        # Position relative to stage (x = Left/Right along self.side, y = Back/Forward along self.fwd, z = Up/Down)
        loc = (
            self.side * float(member.get('x', 0.0))
            + self.fwd * float(member.get('y', 0.0))
            + unreal.Vector(0.0, 0.0, float(member.get('z', 0.0)))
        )
        rot = unreal.Rotator(roll=0.0, pitch=0.0, yaw=float(member.get('yaw', 0.0)))
        try:
            actor.set_actor_location_and_rotation(loc, rot, False, True)
        except Exception:
            pass

        vis = bool(member.get('visible', True))
        try:
            actor.set_actor_hidden_in_game(not vis)
        except Exception:
            pass

        face, body = self._get_actor_meshes(actor)
        for comp in (face, body):
            if comp is not None:
                try:
                    comp.set_visibility(vis)
                except Exception:
                    pass
        try:
            for g in actor.get_components_by_class(unreal.GroomComponent):
                if g is not None:
                    g.set_visibility(vis)
        except Exception:
            pass

        # Apply body pose synchronously directly on Body (works reliably even when UE runs hidden/minimized)
        pose_id = str(member.get('pose') or 'relaxed').strip().lower()
        pose_time = _clamp(float(member.get('pose_time', 0.25)), 0.0, 1.0)
        emote_id = str(member.get('emote') or 'neutral').strip().lower()

        if body is not None:
            try:
                if pose_id in ('neutral', 'none', ''):
                    body.set_animation_mode(unreal.AnimationMode.ANIMATION_BLUEPRINT)
                    body.override_animation_data(None, is_looping=False, is_playing=False, position=0.0)
                    body.set_animation_mode(unreal.AnimationMode.ANIMATION_BLUEPRINT)
                else:
                    anim = self._load_pose_anim(pose_id)
                    if anim is not None:
                        dur = max(0.001, float(anim.get_play_length()))
                        if self._body_pp_cls is None:
                            self._body_pp_cls = unreal.load_class(None, '/MetaHumanCharacter/Body/ABP_Body_PostProcess.ABP_Body_PostProcess_C')
                        if self._body_pp_cls is not None and body.get_post_process_instance() is None:
                            try:
                                body.set_override_post_process_anim_bp(self._body_pp_cls)
                            except Exception:
                                pass
                        body.set_update_animation_in_editor(True)
                        body.set_enable_animation(True)
                        body.set_animation_mode(unreal.AnimationMode.ANIMATION_BLUEPRINT)
                        body.override_animation_data(anim, is_looping=False, is_playing=False, position=float(dur * pose_time))
            except Exception as exc:
                _log(f'Pose apply note ({member["id"]}): {exc}')

        # Transfer real skeletal skin weights onto preview outfit & bind leader pose AFTER Body is posed so sleeves drape immediately
        if str(member.get('outfit') or 'clothed').strip().lower() != 'underwear':
            self._ensure_cloth_skin_weights(actor)
            ostyle = member.get('outfit_style') or (self.outfit_style if member['id'] == 'main' else DEFAULT_OUTFIT_STYLE)
            self._apply_outfit_style_sync(ostyle, actor=actor, persist_main=False)

        # Sync Face cleanly: follow Body pose seamlessly when neutral, or evaluate expression through RigLogic
        if face is not None:
            try:
                if emote_id == 'neutral':
                    face.set_animation_mode(unreal.AnimationMode.ANIMATION_BLUEPRINT)
                    face.override_animation_data(None, is_looping=False, is_playing=False, position=0.0)
                    face.set_animation_mode(unreal.AnimationMode.ANIMATION_BLUEPRINT)
                    if body is not None and pose_id not in ('neutral', 'none', ''):
                        face.set_leader_pose_component(body, True, True)
                    else:
                        face.set_leader_pose_component(None)
                else:
                    face.set_leader_pose_component(None)
                    self._apply_emote_curves_sync(face, emote_id, pos_norm=None)
            except Exception as exc:
                _log(f'Cast face emote sync note ({member["id"]}): {exc}')

        if member['id'] == 'main':
            self.current_emote = emote_id
            self._apply_fantasy_skin_tint()
            if self.outfit_mode == 'underwear':
                self._clear_body_hide_mask()

    def _cleanup_photo_mode_sync(self):
        """Destroy Photo Mode co-star actors & drivers, release edit handles & RTs, and restore Edit Mode state."""
        self._refine_times = []
        for cid in list(self._photo_drivers.keys()):
            self._destroy_photo_driver_sync(cid)
        sub = _sub()
        released_chs = set()
        for cid, handle in list(self._photo_costar_handles.items()):
            act = handle.get('actor') if isinstance(handle, dict) else None
            ch = handle.get('ch') if isinstance(handle, dict) else None
            added = bool(handle.get('added_by_us', False)) if isinstance(handle, dict) else False
            if act is not None:
                try:
                    _eas().destroy_actor(act)
                except Exception:
                    pass
            if added and ch is not None and ch is not self.ch and id(ch) not in released_chs:
                released_chs.add(id(ch))
                try:
                    if sub.is_object_added_for_editing(ch):
                        sub.remove_object_to_edit(ch)
                except Exception:
                    pass
        self._photo_costar_handles = {}
        self.photo_cast = []

        was_photo = self.photo_mode
        self.photo_mode = False

        if was_photo and self.actor is not None:
            try:
                self.actor.set_actor_location_and_rotation(unreal.Vector(0, 0, 0), unreal.Rotator(0, 0, 0), False, True)
                self.actor.set_actor_hidden_in_game(False)
            except Exception:
                pass
            face, body = self._get_mesh_components()
            for comp in (face, body):
                if comp is not None:
                    try:
                        comp.set_visibility(True)
                    except Exception:
                        pass
            if face is not None:
                try:
                    face.set_leader_pose_component(None)
                except Exception:
                    pass
            if body is not None:
                try:
                    body.set_override_post_process_anim_bp(None)
                    body.set_animation_mode(unreal.AnimationMode.ANIMATION_BLUEPRINT)
                    body.override_animation_data(None, is_looping=False, is_playing=False, position=0.0)
                    body.set_animation_mode(unreal.AnimationMode.ANIMATION_BLUEPRINT)
                except Exception:
                    pass
            # Restore Edit Mode outfit mode & style cleanly
            self.outfit_mode = self._photo_saved_outfit_mode or 'clothed'
            self.outfit_style = dict(self._photo_saved_outfit_style or DEFAULT_OUTFIT_STYLE)
            self._apply_outfit_visibility_only(self.outfit_mode, actor=self.actor)
            if self.outfit_mode != 'underwear':
                self._ensure_cloth_skin_weights(self.actor)
                self._apply_outfit_style_sync(self.outfit_style, actor=self.actor, persist_main=False)
            try:
                for g in self.actor.get_components_by_class(unreal.GroomComponent):
                    if g is not None:
                        g.set_visibility(True)
            except Exception:
                pass
            self.current_emote = self._photo_saved_emote or 'neutral'
            self.emote_pos = self._photo_saved_emote_pos or 0.0
            self._sync_face_body_seam()
            self._apply_fantasy_skin_tint()
            if self.outfit_mode == 'underwear':
                self._clear_body_hide_mask()
            if self.overlays:
                self._rebuild_all_overlay_actors(preserve_cache=True)

        if was_photo and self._photo_saved_light_cfg is not None:
            self.light_cfg = copy.deepcopy(self._photo_saved_light_cfg)
            self._photo_saved_light_cfg = None
            if self.light_actors.get('key') is not None:
                self._apply_lights_inplace()

        if self.cap is not None:
            if self.rt_hq is not None:
                try:
                    self.cap.capture_component2d.set_editor_property('texture_target', self.rt_hq)
                except Exception:
                    pass
            self._apply_capture_post_process_and_flags()

        # Release Photo Mode RTs to reclaim VRAM immediately on exit
        _release_rt(self.rt_photo_draft)
        _release_rt(self.rt_photo_hq)
        self.rt_photo_draft = None
        self.rt_photo_hq = None

        if self.actor is not None:
            self._apply_edit_studio_backdrop_sync()
        else:
            self._set_photo_stage_visible(False)

        if was_photo:
            _collect_garbage()

    def list_saved_photos(self, limit=60):
        out = []
        if not os.path.isdir(PHOTOS_DIR):
            return out
        items = []
        for fn in os.listdir(PHOTOS_DIR):
            if not fn.lower().endswith('.png'):
                continue
            fp = os.path.join(PHOTOS_DIR, fn)
            if not os.path.isfile(fp):
                continue
            try:
                st = os.stat(fp)
                items.append((st.st_mtime, st.st_size, fn))
            except Exception:
                continue
        items.sort(key=lambda x: -x[0])
        for mtime, sz, fn in items[:limit]:
            out.append({
                'filename': fn,
                'url': f'/api/photo/file/{urllib.parse.quote(fn)}',
                'size_kb': round(sz / 1024.0, 1),
                'updated': time.strftime('%d %b %H:%M', time.localtime(mtime)),
                'mtime': mtime,
            })
        return out

    def delete_saved_photo(self, filename):
        raw_fn = str(filename or '').strip()
        if (
            not raw_fn
            or '/' in raw_fn
            or '\\' in raw_fn
            or '..' in raw_fn
            or '\x00' in raw_fn
            or os.path.basename(raw_fn) != raw_fn
            or not re.fullmatch(r'[A-Za-z0-9._-]+\.png', raw_fn, re.IGNORECASE)
        ):
            raise ValueError('Invalid photo filename')
        photos_root = os.path.realpath(PHOTOS_DIR)
        real_fp = os.path.realpath(os.path.join(photos_root, raw_fn))
        if not real_fp.startswith(photos_root + os.sep):
            raise ValueError('Invalid photo path')
        if not os.path.isfile(real_fp):
            raise ValueError('Photo not found')
        os.remove(real_fp)
        return {'ok': True, 'deleted': raw_fn, 'photos': self.list_saved_photos()}

    def read_photo_state(self):
        return {
            'active': self.photo_mode,
            'aspect': self.photo_aspect,
            'camera': copy.deepcopy(self.photo_cam),
            'backdrop': dict(self.photo_backdrop),
            'filter': {k: v for k, v in self.photo_filter.items() if k not in ('gamma', 'gain', 'label')},
            'lighting': dict(self.photo_lighting),
            'cast': copy.deepcopy(self.photo_cast),
            'photos': self.list_saved_photos(),
        }

    def enter_photo_mode_gen(self, spec=None):
        if not self.ch or not self.actor:
            raise RuntimeError('No active character')
        self._refine_times = []
        spec = spec or {}
        want_aspect = str(spec.get('aspect') or spec.get('aspect_ratio') or self.photo_aspect).strip()
        if want_aspect in PHOTO_ASPECT_RATIOS:
            self.photo_aspect = want_aspect

        if not self.photo_mode:
            self._photo_saved_light_cfg = copy.deepcopy(self.light_cfg)
            self._photo_saved_emote = self.current_emote
            self._photo_saved_emote_pos = self.emote_pos
            self._photo_saved_outfit_mode = self.outfit_mode
            self._photo_saved_outfit_style = dict(self.outfit_style)
            self.photo_mode = True
            self.photo_cast = [{
                'id': 'main',
                'is_main': True,
                'name': self.char_name or 'Main',
                'asset_path': self.char_path or '',
                'x': 0.0,
                'y': 0.0,
                'z': 0.0,
                'yaw': 0.0,
                'pose': 'relaxed',
                'pose_time': 0.25,
                'emote': self.current_emote,
                'visible': True,
                'outfit': self.outfit_mode,
                'outfit_style': dict(self.outfit_style),
            }]
            self._apply_photo_camera_preset('waist_up')

        self._ensure_photo_stage_actors()
        self._apply_photo_backdrop_sync()
        self._apply_photo_lights_inplace()
        self._create_photo_render_targets()
        self._apply_capture_post_process_and_flags()
        if self.photo_cast:
            self._apply_cast_member_sync(self.photo_cast[0])
        self._ensure_grooms_applied(force_dirty=True)
        # Single consolidated 8-tick realtime pulse for pose + cloth + HairStrands (avoids 20-tick double pulse!)
        yield from self._pulse_photo_pose_ticks_gen(ticks=8)
        yield from self.capture_frame_now(warmup_ticks=3, draft=False, reinit_grooms=False)

    def exit_photo_mode_gen(self):
        self._cleanup_photo_mode_sync()
        if self.ch and self.actor:
            self._update_face_frame()
            for _ in range(2):
                yield
            yield from self.capture_frame_now(warmup_ticks=3, draft=False)

    def photo_camera_gen(self, spec):
        if not self.ch or not self.actor:
            raise RuntimeError('No active character')
        if not self.photo_mode:
            yield from self.enter_photo_mode_gen(spec)
            return
        draft = bool(spec.get('draft', False))
        want_aspect = spec.get('aspect') or spec.get('aspect_ratio')
        aspect_changed = False
        if want_aspect and str(want_aspect).strip() in PHOTO_ASPECT_RATIOS:
            na = str(want_aspect).strip()
            if na != self.photo_aspect:
                self.photo_aspect = na
                self._create_photo_render_targets()
                aspect_changed = True
        if aspect_changed and not spec.get('preset') and not spec.get('reset') and not spec.get('pos') and self.photo_cam.get('preset') not in ('custom', '', None):
            self._apply_photo_camera_preset(self.photo_cam['preset'])
        self._update_photo_camera_math(spec)
        self._apply_capture_post_process_and_flags()
        yield from self.capture_frame_now(warmup_ticks=1 if draft else 3, draft=draft)

    def photo_backdrop_gen(self, spec):
        if not self.ch or not self.actor:
            raise RuntimeError('No active character')
        draft = bool(spec.get('draft', False))
        pid = spec.get('preset') or spec.get('backdrop') or spec.get('id')
        if pid is not None:
            p = str(pid).strip().lower()
            if p not in PHOTO_BACKDROPS:
                raise ValueError(f'Unknown backdrop preset: {p}')
            meta = PHOTO_BACKDROPS[p]
            self.photo_backdrop['preset'] = p
            if 'glow' not in spec:
                self.photo_backdrop['glow'] = meta['glow']
            if 'floor_gloss' not in spec:
                self.photo_backdrop['floor_gloss'] = meta['floor_gloss']
        if 'custom_color' in spec and spec['custom_color']:
            self.photo_backdrop['custom_color'] = str(spec['custom_color']).strip()
            if pid is None:
                self.photo_backdrop['preset'] = 'custom'
        if 'glow' in spec and spec['glow'] is not None:
            self.photo_backdrop['glow'] = round(_clamp(float(spec['glow']), 0.0, 2.0), 3)
        if 'floor_gloss' in spec and spec['floor_gloss'] is not None:
            self.photo_backdrop['floor_gloss'] = round(_clamp(float(spec['floor_gloss']), 0.0, 1.0), 3)
        self._apply_photo_backdrop_sync()
        yield from self.capture_frame_now(warmup_ticks=1 if draft else 3, draft=draft)

    def photo_filter_gen(self, spec):
        if not self.ch or not self.actor:
            raise RuntimeError('No active character')
        draft = bool(spec.get('draft', False))
        if spec.get('reset'):
            self.photo_filter = dict(PHOTO_FILTERS['natural'])
            self.photo_filter['preset'] = 'natural'
        else:
            pid = spec.get('preset') or spec.get('filter')
            if pid is not None:
                p = str(pid).strip().lower()
                if p not in PHOTO_FILTERS:
                    raise ValueError(f'Unknown photo filter: {p}')
                self.photo_filter = dict(PHOTO_FILTERS[p])
                self.photo_filter['preset'] = p
            bounds = {
                'exposure': (-2.0, 2.0),
                'contrast': (0.6, 1.6),
                'saturation': (0.0, 1.8),
                'temp': (3500.0, 9500.0),
                'tint': (-0.5, 0.5),
                'vignette': (0.0, 1.0),
                'bloom': (0.0, 2.0),
                'grain': (0.0, 0.6),
                'sharpen': (0.0, 1.5),
            }
            manual_touched = False
            for k, (lo, hi) in bounds.items():
                if k in spec and spec[k] is not None:
                    self.photo_filter[k] = round(_clamp(float(spec[k]), lo, hi), 3)
                    manual_touched = True
            if manual_touched and pid is None:
                self.photo_filter['preset'] = 'custom'
        self._apply_capture_post_process_and_flags()
        yield from self.capture_frame_now(warmup_ticks=1 if draft else 3, draft=draft)

    def photo_lighting_gen(self, spec):
        if not self.ch or not self.actor:
            raise RuntimeError('No active character')
        draft = bool(spec.get('draft', False))
        if spec.get('reset'):
            self.photo_lighting = dict(PHOTO_LIGHT_PRESETS['studio'])
            self.photo_lighting['preset'] = 'studio'
        else:
            pid = spec.get('preset') or spec.get('lighting')
            if pid is not None:
                p = str(pid).strip().lower()
                if p not in PHOTO_LIGHT_PRESETS:
                    raise ValueError(f'Unknown photo lighting preset: {p}')
                self.photo_lighting = dict(PHOTO_LIGHT_PRESETS[p])
                self.photo_lighting['preset'] = p
            num_bounds = {
                'key_yaw': (-180.0, 180.0),
                'key_pitch': (-30.0, 75.0),
                'key_intensity': (0.0, 25.0),
                'key_warmth': (-1.0, 1.0),
                'fill_intensity': (0.0, 15.0),
                'rim_intensity': (0.0, 25.0),
                'sky_intensity': (0.0, 2.0),
            }
            for k, (lo, hi) in num_bounds.items():
                if k in spec and spec[k] is not None:
                    self.photo_lighting[k] = round(_clamp(float(spec[k]), lo, hi), 3)
            for ck in ('key_color', 'fill_color', 'rim_color'):
                if ck in spec and spec[ck]:
                    self.photo_lighting[ck] = str(spec[ck]).strip()
        self._apply_photo_lights_inplace()
        yield from self.capture_frame_now(warmup_ticks=1 if draft else 3, draft=draft)

    def photo_cast_add_gen(self, spec):
        if not self.ch or not self.actor:
            raise RuntimeError('No active character')
        if not self.photo_mode:
            yield from self.enter_photo_mode_gen({})
        if len(self.photo_cast) >= 4:
            raise ValueError('Maximum 4 characters in Photo Mode scene')

        source = str(spec.get('source') or '').strip().lower()
        raw_name = str(spec.get('name') or spec.get('character') or spec.get('preset') or '').strip()
        asset_path = str(spec.get('asset_path') or '').strip()
        saved_meta_ft = None
        saved_meta_ostyle = None

        if not asset_path:
            if source == 'preset' or (spec.get('preset') and not spec.get('character')):
                pname = raw_name or 'Dominic'
                asset_path = PRESETS_ROOT + pname
                display_name = pname
            else:
                safe = _safe_name(raw_name) if raw_name else ''
                cdir = os.path.join(CHARS_FS, safe) if safe else ''
                ufn = _find_char_uasset(cdir, safe) if safe else None
                if ufn:
                    asset_path = f'{CHARS_ROOT}{safe}/{os.path.splitext(ufn)[0]}'
                    display_name = safe
                    mfp = os.path.join(cdir, 'meta.json')
                    if os.path.exists(mfp):
                        try:
                            md = json.load(open(mfp, encoding='utf-8'))
                            saved_meta_ft = md.get('fantasy_tint')
                            saved_meta_ostyle = md.get('outfit_style')
                        except Exception:
                            pass
                elif raw_name:
                    asset_path = PRESETS_ROOT + raw_name
                    display_name = raw_name
                else:
                    raise ValueError('Specify a saved character or starter preset to add')
        else:
            display_name = raw_name or asset_path.split('/')[-1].replace('MHC_', '')
            safe_d = _safe_name(display_name)
            mfp = os.path.join(CHARS_FS, safe_d, 'meta.json')
            if os.path.exists(mfp):
                try:
                    md = json.load(open(mfp, encoding='utf-8'))
                    saved_meta_ft = md.get('fantasy_tint')
                    saved_meta_ostyle = md.get('outfit_style')
                except Exception:
                    pass

        norm_target = asset_path.split('.')[0].rstrip('/').lower()
        norm_main = (self.char_path or '').split('.')[0].rstrip('/').lower()
        if norm_target and norm_target == norm_main:
            raise ValueError('That character is already on stage as your main character.')
        for existing_m in self.photo_cast:
            ex_norm = str(existing_m.get('asset_path') or '').split('.')[0].rstrip('/').lower()
            if norm_target and ex_norm == norm_target:
                raise ValueError(f'"{display_name}" is already in the Photo Mode scene.')

        ch = unreal.load_asset(asset_path)
        if ch is None:
            raise ValueError(f'Could not find the character "{display_name}" to add to Photo Mode.')
        if ch is self.ch:
            raise ValueError('That character is already on stage as your main character.')

        sub = _sub()
        added_by_us = False
        if not sub.is_object_added_for_editing(ch):
            if not sub.try_add_object_to_edit(ch):
                raise RuntimeError(f'Could not load {display_name} for Photo Mode')
            added_by_us = True

        self.styling_hair = True
        try:
            actor = sub.spawn_meta_human_actor(ch, True)
            if actor is None:
                if added_by_us:
                    sub.remove_object_to_edit(ch)
                raise RuntimeError(f'Could not spawn {display_name}')
            for _ in range(3):
                yield
            try:
                _assemble_for_preview_sync(ch)
            except Exception as exc:
                _log(f'Co-star assemble note ({display_name}): {exc}')
            for _ in range(4):
                yield

            used_ids = {m['id'] for m in self.photo_cast}
            cid = next((f'costar_{i}' for i in range(1, 10) if f'costar_{i}' not in used_ids), f'costar_{len(self.photo_cast)}')
            slot_presets = [
                (65.0, -12.0, -15.0),
                (-65.0, -12.0, 15.0),
                (130.0, -24.0, -22.0),
            ]
            def_x, def_y, def_yaw = slot_presets[0]
            for sx, sy, syaw in slot_presets:
                occupied = any(
                    (not m.get('is_main')) and abs(float(m.get('x', 0.0)) - sx) < 25.0
                    for m in self.photo_cast
                )
                if not occupied:
                    def_x, def_y, def_yaw = sx, sy, syaw
                    break

            # Distinct outfit color per co-star so group shots never look like identical white uniforms!
            if isinstance(saved_meta_ostyle, dict) and saved_meta_ostyle.get('color'):
                costar_ostyle = self._normalize_outfit_style(saved_meta_ostyle)
            else:
                costar_palette = ['navy', 'crimson', 'olive', 'plum']
                pick_p = costar_palette[(len(self.photo_cast) - 1) % len(costar_palette)]
                costar_ostyle = self._normalize_outfit_style({'preset': pick_p})

            member = {
                'id': cid,
                'is_main': False,
                'name': display_name,
                'asset_path': asset_path,
                'x': round(float(spec.get('x', def_x)), 1),
                'y': round(float(spec.get('y', def_y)), 1),
                'z': round(float(spec.get('z', 0.0)), 1),
                'yaw': round(float(spec.get('yaw', def_yaw)), 1),
                'pose': str(spec.get('pose') or 'relaxed').strip().lower(),
                'pose_time': round(_clamp(float(spec.get('pose_time', 0.25)), 0.0, 1.0), 3),
                'emote': str(spec.get('emote') or 'neutral').strip().lower(),
                'visible': True,
                'outfit': 'clothed',
                'outfit_style': costar_ostyle,
            }
            self._photo_costar_handles[cid] = {
                'ch': ch,
                'actor': actor,
                'added_by_us': added_by_us,
                'saved_outfit_key': None,
            }
            self.photo_cast.append(member)

            _apply_groom_card_mode(actor, False, force_dirty=True)
            if isinstance(saved_meta_ft, dict):
                self._apply_fantasy_skin_tint_to_actor(actor, saved_meta_ft)
            self._apply_cast_member_sync(member)
            if len(self.photo_cast) >= 2 and spec.get('auto_frame', True):
                self._apply_photo_camera_preset('group_wide')
            self._apply_photo_lights_inplace()
            yield from self._pulse_photo_pose_ticks_gen(ticks=8)
            yield from self.capture_frame_now(warmup_ticks=3, settle_sec=2.2, draft=False, reinit_grooms=True)
        finally:
            self.styling_hair = False

    def _set_costar_outfit_sync(self, cid, mode):
        """Toggle Photo Mode co-star between Clothed & Underwear non-destructively (never mutates starter/saved assets)."""
        actor = self._get_cast_actor(cid)
        if actor is None:
            return
        m = str(mode or 'clothed').strip().lower()
        self._apply_outfit_visibility_only(m, actor=actor)
        if m != 'underwear':
            self._ensure_cloth_skin_weights(actor)
            member = next((cm for cm in self.photo_cast if cm['id'] == cid), None)
            if member and member.get('outfit_style'):
                self._apply_outfit_style_sync(member['outfit_style'], actor=actor, persist_main=False)

    def photo_cast_update_gen(self, spec):
        if not self.ch or not self.actor:
            raise RuntimeError('No active character')
        if not self.photo_mode:
            yield from self.enter_photo_mode_gen({})
        draft = bool(spec.get('draft', False))
        cid = str(spec.get('id') or spec.get('cast_id') or 'main').strip()
        member = next((m for m in self.photo_cast if m['id'] == cid), None)
        if member is None:
            raise ValueError(f'Cast member not found: {cid}')

        for k, lo, hi in (('x', -300.0, 300.0), ('y', -300.0, 300.0), ('z', -100.0, 200.0), ('yaw', -180.0, 180.0)):
            if k in spec and spec[k] is not None:
                member[k] = round(_clamp(float(spec[k]), lo, hi), 1)
        if 'visible' in spec and spec['visible'] is not None:
            member['visible'] = bool(spec['visible'])
        if 'pose' in spec and spec['pose'] is not None:
            p = str(spec['pose']).strip().lower()
            if p not in PHOTO_POSE_MAP and p not in ('neutral', 'none', ''):
                raise ValueError(f'Unknown pose: {p}')
            member['pose'] = p
            if 'pose_time' not in spec and p in PHOTO_POSE_MAP:
                member['pose_time'] = PHOTO_POSE_MAP[p]['default_time']
        if 'pose_time' in spec and spec['pose_time'] is not None:
            member['pose_time'] = round(_clamp(float(spec['pose_time']), 0.0, 1.0), 3)
        if 'emote' in spec and spec['emote'] is not None:
            member['emote'] = str(spec['emote']).strip().lower()

        outfit_changed = False
        if 'outfit' in spec and spec['outfit'] is not None:
            om = str(spec['outfit']).strip().lower()
            if om in ('clothed', 'underwear') and om != member.get('outfit'):
                member['outfit'] = om
                if cid == 'main':
                    self._apply_outfit_sync(om, None)
                else:
                    self._set_costar_outfit_sync(cid, om)
                outfit_changed = True

        if isinstance(spec.get('outfit_style'), dict):
            norm_s = self._normalize_outfit_style(spec['outfit_style'], base=member.get('outfit_style'))
            member['outfit_style'] = norm_s
            act = self._get_cast_actor(cid)
            self._apply_outfit_style_sync(norm_s, actor=act, persist_main=(cid == 'main'))

        pose_or_emote_changed = any(k in spec for k in ('pose', 'pose_time', 'emote'))
        transform_changed = any(k in spec for k in ('x', 'y', 'z', 'yaw'))
        if outfit_changed:
            yield
            self._ensure_grooms_applied(force_dirty=False)
        self._apply_cast_member_sync(member)
        self._apply_photo_lights_inplace()
        need_groom_resync = (not draft) and (pose_or_emote_changed or outfit_changed or transform_changed)
        if need_groom_resync:
            act = self._get_cast_actor(cid)
            if act is not None:
                _apply_groom_card_mode(act, False, force_dirty=True)
            yield from self._pulse_photo_pose_ticks_gen(ticks=8)
        elif draft and pose_or_emote_changed:
            yield from self._pulse_photo_pose_ticks_gen(ticks=4)
        yield from self.capture_frame_now(
            warmup_ticks=1 if draft else 3,
            settle_sec=0.0,
            draft=draft,
            reinit_grooms=False,
        )

    def photo_cast_remove_gen(self, spec):
        if not self.ch or not self.actor:
            raise RuntimeError('No active character')
        cid = str(spec.get('id') or spec.get('cast_id') or '').strip()
        if not cid or cid == 'main':
            raise ValueError('Cannot remove the main character from Photo Mode')
        member = next((m for m in self.photo_cast if m['id'] == cid), None)
        if member is None:
            raise ValueError('Could not find that character in the scene.')
        self._destroy_photo_driver_sync(cid)
        handle = self._photo_costar_handles.pop(cid, None)
        if isinstance(handle, dict):
            act = handle.get('actor')
            ch = handle.get('ch')
            if act is not None:
                try:
                    _eas().destroy_actor(act)
                except Exception:
                    pass
            still_referenced = any(
                isinstance(oh, dict) and oh.get('ch') is ch
                for oh in self._photo_costar_handles.values()
            )
            if handle.get('added_by_us') and ch is not None and ch is not self.ch and not still_referenced:
                try:
                    if _sub().is_object_added_for_editing(ch):
                        _sub().remove_object_to_edit(ch)
                except Exception:
                    pass
        self.photo_cast = [m for m in self.photo_cast if m['id'] != cid]
        _collect_garbage()
        self._apply_photo_lights_inplace()
        yield from self.capture_frame_now(warmup_ticks=3, draft=False)

    def photo_capture_gen(self, spec=None):
        """Render a high-res PNG photo (1080p/1440p/4K) at the selected aspect ratio into C:\\MetaHumanFaceStudio\\Photos\\."""
        if not self.ch or not self.actor:
            raise RuntimeError('No active character')
        spec = spec or {}
        os.makedirs(PHOTOS_DIR, exist_ok=True)
        aspect = str(spec.get('aspect') or spec.get('aspect_ratio') or self.photo_aspect).strip()
        if aspect not in PHOTO_ASPECT_RATIOS:
            aspect = '16:9'
        res_key = str(spec.get('resolution') or spec.get('photo_resolution') or self.graphics_settings.get('photo_resolution', '1080p')).strip().lower()
        if res_key not in PHOTO_RESOLUTIONS:
            res_key = '1080p'
        want_transparent = bool(spec.get('transparent_bg', False)) or (
            self.photo_mode and self.photo_backdrop.get('preset') == 'transparent'
        )

        w, h = PHOTO_RESOLUTIONS[res_key][aspect]
        temp_rt = None
        try:
            temp_rt = unreal.RenderingLibrary.create_render_target2d(
                _world(), w, h, unreal.TextureRenderTargetFormat.RTF_RGBA8_SRGB
            )
        except Exception as exc:
            _log(f'High-res RT alloc note ({w}x{h}): {exc}')
            temp_rt = None

        if temp_rt is None and res_key != '1080p':
            w, h = PHOTO_RESOLUTIONS['1080p'][aspect]
            temp_rt = unreal.RenderingLibrary.create_render_target2d(
                _world(), w, h, unreal.TextureRenderTargetFormat.RTF_RGBA8_SRGB
            )
        if temp_rt is None:
            raise RuntimeError('Your graphics card ran out of memory for that photo size. Try choosing 1080p in Graphics Settings.')

        cc = self.cap.capture_component2d
        restore_rt = self.rt_photo_hq if self.photo_mode else self.rt_hq
        swapped_backdrop_for_alpha = False
        try:
            if want_transparent and (not self.photo_mode or self.photo_backdrop.get('preset') not in ('transparent', 'green_screen')):
                self._apply_photo_backdrop_sync(force_visible=True, preset_override='transparent')
                swapped_backdrop_for_alpha = True

            if self.photo_mode:
                self._position_photo_camera()
            else:
                self._position_camera(compute_landmarks=False)
            self._apply_capture_post_process_and_flags()
            for act in self._all_stage_character_actors():
                try:
                    for comp in act.get_components_by_class(unreal.SkeletalMeshComponent):
                        cn = comp.get_name().lower()
                        if cn.startswith('face') or (self.photo_mode and cn.startswith('body')):
                            comp.set_forced_lod(0)
                    for lod_sync in act.get_components_by_class(unreal.LODSyncComponent):
                        lod_sync.set_editor_property('forced_lod', 0)
                except Exception:
                    pass
            if self.photo_mode:
                yield from self._reinit_grooms_gen()
                cc = self.cap.capture_component2d
                self._position_photo_camera()
            else:
                self._ensure_grooms_applied(force_dirty=False)

            cc.set_editor_property('texture_target', temp_rt)
            for _ in range(4):
                cc.capture_scene()
                yield

            c_slug = _safe_creator_slug(self.get_creator())
            char_slug = _safe_name(self.char_name or 'Character')
            ts = time.strftime('%Y%m%d_%H%M%S', time.localtime())
            suffix = '_cutout' if want_transparent else ''
            base = f'{c_slug}_{char_slug}_{ts}{suffix}' if c_slug else f'{char_slug}_{ts}{suffix}'
            fname = f'{base}.png'
            idx = 2
            while os.path.exists(os.path.join(PHOTOS_DIR, fname)):
                fname = f'{base}_{idx}.png'
                idx += 1

            unreal.RenderingLibrary.export_render_target(_world(), temp_rt, PHOTOS_DIR.replace('\\', '/'), fname)
            out_path = os.path.join(PHOTOS_DIR, fname)
            if want_transparent:
                _chroma_key_png_file(out_path)
            return {
                'ok': True,
                'filename': fname,
                'path': out_path,
                'width': w,
                'height': h,
                'transparent': want_transparent,
                'url': f'/api/photo/file/{urllib.parse.quote(fname)}',
                'photos': self.list_saved_photos(),
            }
        finally:
            if swapped_backdrop_for_alpha:
                if self.photo_mode:
                    self._apply_photo_backdrop_sync()
                else:
                    self._apply_edit_studio_backdrop_sync()
            if restore_rt is not None:
                try:
                    cc.set_editor_property('texture_target', restore_rt)
                except Exception:
                    pass
            _release_rt(temp_rt)
            temp_rt = None

    def open_photos_folder(self):
        os.makedirs(PHOTOS_DIR, exist_ok=True)
        with open(os.path.join(TMP_DIR, 'reveal_export.txt'), 'w', encoding='utf-8') as rf:
            rf.write(f'FOLDER|{PHOTOS_DIR}')
        return {'ok': True, 'path': PHOTOS_DIR}

    def open_exports_folder(self):
        os.makedirs(EXPORTS_DIR, exist_ok=True)
        with open(os.path.join(TMP_DIR, 'reveal_export.txt'), 'w', encoding='utf-8') as rf:
            rf.write(f'FOLDER|{EXPORTS_DIR}')
        return {'ok': True, 'path': EXPORTS_DIR}

    # ---------------- Character Lifecycle ----------------

    def _close_current(self):
        self._refine_times = []
        self._cleanup_photo_mode_sync()
        self._clear_overlay_actors()
        self.overlays = []
        self.current_emote = 'neutral'
        self.emote_pos = 0.0
        self._face_orig_anim_mode = None
        self._saved_jaw_open = None
        had_open = bool(self.actor or self.ch)
        if self.actor:
            try:
                _eas().destroy_actor(self.actor)
            except Exception:
                pass
            self.actor = None
        if self.ch:
            try:
                if _sub().is_object_added_for_editing(self.ch):
                    _sub().remove_object_to_edit(self.ch)
            except Exception:
                pass
            self.ch = None
        if had_open:
            _collect_garbage()

    def _detect_outfit_state(self):
        self.outfit_mode = 'clothed'
        self.saved_outfit_key = None
        try:
            coll = _sub().get_preview_collection(self.ch)
            inst = coll.default_instance
            found_outfit = False
            for sel in inst.get_slot_selection_data():
                slot = str(sel.selection.slot_name)
                if slot == 'Outfits':
                    key = sel.selection.selected_item
                    if key and str(key) and 'None' not in str(key):
                        self.saved_outfit_key = key
                        found_outfit = True
                        break
            self.outfit_mode = 'clothed' if found_outfit else 'underwear'
        except Exception:
            self.outfit_mode = 'clothed'

    def open_character_gen(self, asset_path, char_name, preset_base=None):
        self._set_progress(f'Loading {char_name}...', 15)
        try:
            self._close_current()
            ch = unreal.load_asset(asset_path)
            if ch is None:
                raise RuntimeError(f'Character asset not found: {asset_path}')
            if not _sub().try_add_object_to_edit(ch):
                raise RuntimeError(f'Could not open {asset_path} for editing')
            self.ch = ch
            self.char_path = asset_path
            self.char_name = char_name
            self.base_preset = preset_base or 'Vivian'
            self.sculpt_values = {}
            self.sculpt_eff = {}
            self.blend_weights = {preset_base: 100.0} if preset_base else {}
            self.bust_simple = {'size': 0.0, 'lift': 0.0, 'spacing': 0.0, 'band': 0.0}
            self.fantasy_tint = {'enabled': False, 'color': '#ffffff', 'intensity': 0.65}
            self.outfit_style = dict(DEFAULT_OUTFIT_STYLE)
            self.limbal_preset = 'natural'
            self.body_unlock_ranges = False
            self.undo_stack = []
            self.redo_stack = []
            self._drag_undo_key = None
            self.dirty = False
            self.selected_grooms = {}

            # Restore saved character metadata (base_preset, fantasy_tint, outfit_style, etc.) from meta.json
            char_dir = os.path.join(CHARS_FS, char_name)
            meta_fp = os.path.join(char_dir, 'meta.json')
            if os.path.exists(meta_fp):
                try:
                    md = json.load(open(meta_fp, encoding='utf-8'))
                    if (not preset_base) and md.get('base_preset'):
                        bp = str(md['base_preset']).strip()
                        if bp in PRESET_GENDER:
                            self.base_preset = bp
                            if not self.blend_weights:
                                self.blend_weights = {bp: 100.0}
                    ft_m = md.get('fantasy_tint')
                    if isinstance(ft_m, dict):
                        self.fantasy_tint = {
                            'enabled': bool(ft_m.get('enabled', False)),
                            'color': str(ft_m.get('color') or '#ffffff'),
                            'intensity': round(_clamp(ft_m.get('intensity', 0.65), 0.0, 1.0), 3),
                        }
                    os_m = md.get('outfit_style')
                    if isinstance(os_m, dict):
                        self.outfit_style = self._normalize_outfit_style(os_m)
                    if 'body_unlock_ranges' in md:
                        self.body_unlock_ranges = bool(md['body_unlock_ranges'])
                    bs_m = md.get('bust_simple')
                    if isinstance(bs_m, dict):
                        for bk in ('size', 'lift', 'spacing', 'band'):
                            if bk in bs_m:
                                self.bust_simple[bk] = round(_clamp(bs_m[bk], -1.0, 1.0), 3)
                    if md.get('limbal_preset'):
                        self.limbal_preset = str(md['limbal_preset'])
                except Exception:
                    pass

            self._set_progress('Loading face & body...', 40)
            self.actor = _sub().spawn_meta_human_actor(ch, True)
            for _ in range(3):
                yield

            self._set_progress('Styling hair & lighting...', 68)
            self.styling_hair = True
            try:
                _sub().assemble_for_preview(character=ch)
                _sub().commit_face_state(ch)
                _finish_groom_bindings_cmd()
            except Exception as exc:
                _log(f'assemble_for_preview note: {exc}')
            for _ in range(3):
                yield

            self._detect_outfit_state()
            self._apply_edit_studio_backdrop_sync()
            self._post_assembly_sync(force_groom_dirty=True, sync_seam=True)
            self._update_face_frame()
            self._apply_lights_inplace()
            self._classify_landmarks()
            self._load_overlays_from_disk()

            self._set_progress('Rendering studio portrait...', 88)
            yield from self.capture_frame_now(warmup_ticks=4, settle_sec=2.4, draft=False, reinit_grooms=True)
            self.starter_png = self.latest_png
            self.starter_mime = self.latest_mime
            self.starter_snapshot = self._capture_snapshot()
            # Ensure Gallery & Photo Mode My Saved always have a real portrait preview.png
            self._save_preview_thumb(char_dir, force=False)
            self._cache_share_code_file(char_dir)
            self.schedule_refine((2.0,))
        finally:
            self.styling_hair = False
            self._set_progress('Ready', 100)

    def create_character_gen(self, name, preset):
        safe = _allocate_unique_char_name(name)
        folder = f'{CHARS_ROOT}{safe}'
        asset_path = f'{folder}/MHC_{safe}'
        eal = _eal()
        self._set_progress(f'Creating {safe} from {preset}...', 10)
        src = PRESETS_ROOT + preset
        actual_preset = preset
        if not eal.does_asset_exist(src):
            src = PRESETS_ROOT + 'Vivian'
            actual_preset = 'Vivian'
        eal.make_directory(folder)
        ch = eal.duplicate_asset(src, asset_path)
        if ch is None:
            raise RuntimeError(f'Could not duplicate preset {preset}')
        eal.save_loaded_asset(ch, only_if_is_dirty=False)
        char_dir = os.path.join(CHARS_FS, safe)
        os.makedirs(char_dir, exist_ok=True)
        self._write_char_meta(char_dir, base_preset=actual_preset, outfit_style=dict(DEFAULT_OUTFIT_STYLE))
        yield from self.open_character_gen(asset_path, safe, preset_base=actual_preset)
        self._save_preview_thumb(char_dir, force=True)
        self._write_char_meta(char_dir, base_preset=actual_preset)
        self._cache_share_code_file(char_dir)

    def rename_character_gen(self, new_name, old_name=None):
        new_safe = _safe_name(new_name)
        target_old = _safe_name(old_name) if old_name else self.char_name
        if not target_old:
            raise RuntimeError('No character specified to rename')
        if new_safe == target_old:
            return {'ok': True, 'name': new_safe, 'asset_path': f'{CHARS_ROOT}{new_safe}/MHC_{new_safe}'}

        old_dir = os.path.join(CHARS_FS, target_old)
        new_dir = os.path.join(CHARS_FS, new_safe)
        if os.path.exists(new_dir):
            raise RuntimeError(f'A character named {new_safe} already exists')

        was_active = (self.ch is not None and self.char_name == target_old)
        preserved = None
        if was_active:
            preserved = {
                'undo_stack': copy.deepcopy(self.undo_stack),
                'redo_stack': copy.deepcopy(self.redo_stack),
                'sculpt_values': copy.deepcopy(self.sculpt_values),
                'sculpt_eff': copy.deepcopy(self.sculpt_eff),
                'blend_weights': copy.deepcopy(self.blend_weights),
                'overlays': copy.deepcopy(self.overlays),
                'body_unlock_ranges': self.body_unlock_ranges,
                'limbal_preset': self.limbal_preset,
                'bust_simple': copy.deepcopy(self.bust_simple),
                'fantasy_tint': copy.deepcopy(self.fantasy_tint),
                'outfit_style': dict(self.outfit_style),
                'starter_snapshot': copy.deepcopy(self.starter_snapshot),
                'starter_png': self.starter_png,
                'starter_mime': self.starter_mime,
                'current_emote': self.current_emote,
                'emote_pos': self.emote_pos,
                'cam': copy.deepcopy(self.cam),
                'light_cfg': copy.deepcopy(self.light_cfg),
            }
            self.save_current()
            self._close_current()

        eal = _eal()
        old_fn = _find_char_uasset(old_dir, target_old)
        old_base = os.path.splitext(old_fn)[0] if old_fn else f'MHC_{target_old}'
        old_asset = f'{CHARS_ROOT}{target_old}/{old_base}'
        new_folder = f'{CHARS_ROOT}{new_safe}'
        new_asset = f'{new_folder}/MHC_{new_safe}'

        eal.make_directory(new_folder)
        ok = eal.rename_asset(old_asset, new_asset)
        if not ok:
            _log(f'Unreal rename_asset failed: {old_asset} -> {new_asset}')
            raise RuntimeError('Could not rename that character right now. Please try a different name.')

        os.makedirs(new_dir, exist_ok=True)
        if os.path.isdir(old_dir):
            for fn in os.listdir(old_dir):
                if fn.lower().endswith('.uasset') or fn.lower().endswith('.uexp'):
                    continue
                src_f = os.path.join(old_dir, fn)
                dst_f = os.path.join(new_dir, fn)
                if os.path.isfile(src_f):
                    shutil.copy2(src_f, dst_f)
            try:
                eal.delete_directory(f'{CHARS_ROOT}{target_old}')
            except Exception:
                pass
            shutil.rmtree(old_dir, ignore_errors=True)

        self._write_char_meta(new_dir)
        res = {'ok': True, 'name': new_safe, 'asset_path': new_asset}
        if was_active:
            yield from self.open_character_gen(new_asset, new_safe, preset_base=self.base_preset)
            if preserved is not None:
                self.undo_stack = preserved['undo_stack']
                self.redo_stack = preserved['redo_stack']
                self.sculpt_values = preserved['sculpt_values']
                self.sculpt_eff = preserved['sculpt_eff']
                self.blend_weights = preserved['blend_weights']
                self.body_unlock_ranges = preserved['body_unlock_ranges']
                self.limbal_preset = preserved['limbal_preset']
                self.bust_simple = preserved['bust_simple']
                self.fantasy_tint = preserved['fantasy_tint']
                self.outfit_style = dict(preserved['outfit_style'])
                self.starter_snapshot = preserved['starter_snapshot']
                if preserved['starter_png']:
                    self.starter_png = preserved['starter_png']
                    self.starter_mime = preserved['starter_mime']
                if preserved['overlays'] and not self.overlays:
                    self.overlays = preserved['overlays']
                    self._save_overlays_meta()
                    self._rebuild_all_overlay_actors(preserve_cache=False)
                self.cam = preserved['cam']
                self.light_cfg = preserved['light_cfg']
                self._apply_lights_inplace()
                self._apply_fantasy_skin_tint()
                self._apply_outfit_style_sync(self.outfit_style, actor=self.actor, persist_main=False)
                if preserved['current_emote'] != 'neutral':
                    face, _body = self._get_mesh_components()
                    if face is not None:
                        self._apply_emote_curves_sync(face, preserved['current_emote'], pos_norm=preserved['emote_pos'])
                    self.current_emote = preserved['current_emote']
                    self.emote_pos = preserved['emote_pos']
                yield from self.capture_frame_now(warmup_ticks=3, draft=False)
            res['state'] = self.read_state()
        return res

    def duplicate_character(self, name, new_name=None):
        src_safe = _safe_name(name)
        src_dir = os.path.join(CHARS_FS, src_safe)
        if not os.path.isdir(src_dir):
            raise RuntimeError(f'Character not found: {src_safe}')
        if new_name:
            dst_safe = _safe_name(new_name)
        else:
            dst_safe = f'{src_safe}_Copy'
            idx = 2
            while os.path.exists(os.path.join(CHARS_FS, dst_safe)):
                dst_safe = f'{src_safe}_Copy{idx}'
                idx += 1
        dst_dir = os.path.join(CHARS_FS, dst_safe)
        if os.path.exists(dst_dir):
            raise RuntimeError(f'Character already exists: {dst_safe}')

        if self.ch and self.char_name == src_safe and self.dirty:
            self.save_current()

        src_fn = _find_char_uasset(src_dir, src_safe)
        if not src_fn:
            raise RuntimeError(f'Could not find the saved character file for {src_safe}.')
        src_base = os.path.splitext(src_fn)[0]
        src_asset = f'{CHARS_ROOT}{src_safe}/{src_base}'
        dst_folder = f'{CHARS_ROOT}{dst_safe}'
        dst_asset = f'{dst_folder}/MHC_{dst_safe}'

        eal = _eal()
        eal.make_directory(dst_folder)
        dup = eal.duplicate_asset(src_asset, dst_asset)
        if dup is None:
            raise RuntimeError(f'Failed to duplicate {src_safe}')
        eal.save_loaded_asset(dup, only_if_is_dirty=False)

        os.makedirs(dst_dir, exist_ok=True)
        for fn in os.listdir(src_dir):
            if fn.lower().endswith('.uasset') or fn.lower().endswith('.uexp'):
                continue
            s = os.path.join(src_dir, fn)
            if os.path.isfile(s):
                shutil.copy2(s, os.path.join(dst_dir, fn))
        self._write_char_meta(dst_dir)
        return {'ok': True, 'name': dst_safe, 'saved': self.list_saved_characters()}

    def delete_character(self, name):
        safe = _safe_name(name)
        if self.ch and self.char_name == safe:
            self._close_current()
            self.char_name = None
            self.char_path = None
        try:
            _eal().delete_directory(f'{CHARS_ROOT}{safe}')
        except Exception:
            pass
        char_dir = os.path.join(CHARS_FS, safe)
        if os.path.isdir(char_dir):
            shutil.rmtree(char_dir, ignore_errors=True)
        return {'ok': True, 'saved': self.list_saved_characters()}

    # ---------------- Blend & 8-Region Extreme Sculpt ----------------

    def _preset_coeffs(self, name):
        if name in self.preset_coeff_cache:
            return self.preset_coeff_cache[name]
        ch = unreal.load_asset(PRESETS_ROOT + name)
        if ch is None:
            raise RuntimeError(f'Preset not found: {name}')
        sub = _sub()
        added = False
        if not sub.is_object_added_for_editing(ch):
            if not sub.try_add_object_to_edit(ch):
                raise RuntimeError(f'Cannot read preset {name}')
            added = True
        try:
            coeffs = list(sub.get_face_model_coefficients(ch))
            self.preset_coeff_cache[name] = coeffs
            return coeffs
        finally:
            if added:
                sub.remove_object_to_edit(ch)
                _collect_garbage()

    def apply_blend_gen(self, weights, draft=False):
        if not self.ch:
            raise RuntimeError('No active character')
        valid = {k: float(v) for k, v in (weights or {}).items() if float(v) > 0.0}
        if not valid:
            return
        self._maybe_push_undo('blend', is_draft=draft)
        sub = _sub()
        cur_coeffs = list(sub.get_face_model_coefficients(self.ch))
        weighted = []
        for pname, w in valid.items():
            c = self._preset_coeffs(pname)
            if c and len(c) == len(cur_coeffs):
                weighted.append((c, w))
        if cur_coeffs and weighted:
            mix = _blend_patch_blend_pca(cur_coeffs, weighted)
            sub.set_face_model_coefficients(self.ch, mix)
            sub.commit_face_state(self.ch)
        self.blend_weights = valid
        self.sculpt_values = {}
        self.sculpt_eff = {}
        self.dirty = True
        self._classify_landmarks()
        yield from self.capture_frame_now(warmup_ticks=1 if draft else 3, draft=draft)

    def _make_landmark_vec(self, d_lat, d_fwd, d_z):
        lat_idx = self.landmark_axes.get('lat_idx', 0)
        fwd_idx = self.landmark_axes.get('fwd_idx', 1)
        fwd_sign = self.landmark_axes.get('fwd_sign', 1.0)
        arr = [0.0, 0.0, float(d_z)]
        arr[lat_idx] = float(d_lat)
        arr[fwd_idx] = float(d_fwd) * fwd_sign
        return unreal.Vector(arr[0], arr[1], arr[2])

    def _apply_sculpt_slider_sync(self, region, control, target_val, symmetry='both', range_mult=1.0):
        """Apply sculpt slider delta with exact per-side (left/right) effective tracking.

        target_val is already in effective sculpt units [-4.0 .. +4.0], so switching
        between 1x / 2x / 4x range modes or Both -> Left/Right NEVER causes jumps!
        """
        sym = str(symmetry or 'both').strip().lower()
        if sym not in ('both', 'left', 'right'):
            sym = 'both'
        val = _clamp(target_val, -4.0, 4.0)
        ui_key = f'{region}.{control}'
        left_key = f'{ui_key}:left'
        right_key = f'{ui_key}:right'

        # Support legacy snapshots that stored only ui_key without :left/:right
        legacy_eff = float(self.sculpt_eff.get(ui_key, 0.0))
        prev_l = float(self.sculpt_eff.get(left_key, legacy_eff))
        prev_r = float(self.sculpt_eff.get(right_key, legacy_eff))

        if sym == 'left':
            dv_l = val - prev_l
            dv_r = 0.0
            new_l, new_r = val, prev_r
            if abs(dv_l) < 1e-4:
                return False
        elif sym == 'right':
            dv_l = 0.0
            dv_r = val - prev_r
            new_l, new_r = prev_l, val
            if abs(dv_r) < 1e-4:
                return False
        else:
            dv_l = val - prev_l
            dv_r = val - prev_r
            new_l, new_r = val, val
            if abs(dv_l) < 1e-4 and abs(dv_r) < 1e-4:
                return False

        all_entries = list(self.sculpt_regions.get(region, []))
        if not all_entries:
            return False

        # Compute symmetric region bounds from full region so Left/Right match Both identically!
        bounds = {
            'z_min': min(e['dz'] for e in all_entries),
            'z_max': max(e['dz'] for e in all_entries),
            'l_min': min(e['alat_cm'] for e in all_entries),
            'l_max': max(e['alat_cm'] for e in all_entries),
            'f_min': min(e['d_fwd'] for e in all_entries),
            'f_max': max(e['d_fwd'] for e in all_entries),
        }

        if sym == 'left':
            filt = [e for e in all_entries if e['d_left'] >= -0.25]
            entries = filt or all_entries
        elif sym == 'right':
            filt = [e for e in all_entries if e['d_left'] <= 0.25]
            entries = filt or all_entries
        else:
            entries = all_entries

        scale_cm = 0.85
        indices, deltas = [], []
        for e in entries:
            if sym == 'left':
                dv = dv_l
            elif sym == 'right':
                dv = dv_r
            else:
                if abs(e['d_left']) < 0.25:
                    dv = 0.5 * (dv_l + dv_r)
                elif e['d_left'] >= 0.25:
                    dv = dv_l
                else:
                    dv = dv_r
            if abs(dv) < 1e-5:
                continue
            d_lat, d_fwd, d_z = _compute_sculpt_delta(region, control, dv, scale_cm, e, bounds)
            if abs(d_lat) < 1e-6 and abs(d_fwd) < 1e-6 and abs(d_z) < 1e-6:
                continue
            indices.append(e['i'])
            deltas.append(self._make_landmark_vec(d_lat, d_fwd, d_z))

        if not indices:
            return False
        sub = _sub()
        sub.translate_face_landmarks(self.ch, indices, deltas)
        sub.commit_face_state(self.ch)
        self.sculpt_eff[left_key] = new_l
        self.sculpt_eff[right_key] = new_r
        self.sculpt_eff[ui_key] = 0.5 * (new_l + new_r)
        self.sculpt_values[left_key] = round(new_l, 3)
        self.sculpt_values[right_key] = round(new_r, 3)
        self.sculpt_values[ui_key] = round(0.5 * (new_l + new_r), 3)
        self.dirty = True
        return True

    def _find_mirror_landmark(self, idx):
        """Find symmetric counterpart landmark index across face midline."""
        lms = list(_sub().get_face_landmarks(self.ch))
        if idx < 0 or idx >= len(lms):
            return None
        lat_idx = self.landmark_axes.get('lat_idx', 0)
        fwd_idx = self.landmark_axes.get('fwd_idx', 1)
        cx = self.landmark_axes.get('cx', 0.0)
        p = lms[idx]
        p_lat = (p.x if lat_idx == 0 else p.y) - cx
        if abs(p_lat) < 0.35:
            return None
        p_fwd = p.y if fwd_idx == 1 else p.x
        best_j = None
        best_d = 2.2
        for j, q in enumerate(lms):
            if j == idx:
                continue
            q_lat = (q.x if lat_idx == 0 else q.y) - cx
            q_fwd = q.y if fwd_idx == 1 else q.x
            d = math.sqrt((q_lat + p_lat) ** 2 + (q_fwd - p_fwd) ** 2 + (q.z - p.z) ** 2)
            if d < best_d:
                best_d = d
                best_j = j
        return best_j

    def apply_sculpt_gen(self, payload):
        """Apply either Simple/Advanced 8-region slider delta OR direct 3D landmark point drag."""
        if not self.ch:
            raise RuntimeError('No active character')
        draft = bool(payload.get('draft', False))
        sym = str(payload.get('symmetry', 'both')).strip().lower()
        if self.current_emote != 'neutral':
            self._reset_emote_to_neutral_silent()

        if payload.get('mode') == 'point':
            idx = int(payload['index'])
            self._maybe_push_undo(f'sculpt:point:{idx}', is_draft=draft)
            dx = float(payload.get('dx', 0.0))
            dy = float(payload.get('dy', 0.0))
            dz = float(payload.get('dz', 0.0))
            indices = [idx]
            deltas = [self._make_landmark_vec(dx, dy, dz)]
            if sym == 'both':
                mirror = self._find_mirror_landmark(idx)
                if mirror is not None:
                    indices.append(mirror)
                    deltas.append(self._make_landmark_vec(-dx, dy, dz))
            sub = _sub()
            sub.translate_face_landmarks(self.ch, indices, deltas)
            sub.commit_face_state(self.ch)
            self.dirty = True
            yield from self.capture_frame_now(warmup_ticks=1 if draft else 3, draft=draft)
            return

        region = str(payload.get('region', 'nose')).strip().lower()
        control = str(payload.get('control', 'width')).strip().lower()
        target_val = float(payload.get('value', 0.0))
        range_mult = float(payload.get('range_mult', 1.0))
        self._maybe_push_undo(f'sculpt:{region}:{control}:{sym}', is_draft=draft)
        changed = self._apply_sculpt_slider_sync(region, control, target_val, symmetry=sym, range_mult=range_mult)
        if changed:
            yield from self.capture_frame_now(warmup_ticks=1 if draft else 3, draft=draft)

    # ---------------- Skin, Eyes, Makeup, Teeth ----------------

    def apply_skin_gen(self, spec):
        if not self.ch:
            raise RuntimeError('No active character')
        draft = bool(spec.get('draft', False))
        self._maybe_push_undo(_undo_key_for_spec('skin', spec), is_draft=draft)
        sub = _sub()
        cur = self.ch.get_editor_property('skin_settings')
        skin_dirty = False
        if 'skin' in spec and isinstance(spec['skin'], dict):
            sk = cur.get_editor_property('skin')
            for k, v in spec['skin'].items():
                if k == 'fantasy_tint':
                    continue
                try:
                    if k in ('face_texture_index', 'body_texture_index'):
                        sk.set_editor_property(k, int(v))
                    elif k == 'show_top_underwear':
                        sk.set_editor_property(k, bool(v))
                    elif k in ('fingernail_tint_color', 'toenail_tint_color') or (isinstance(v, str) and v.startswith('#')):
                        sk.set_editor_property(k, _linear_from_hex(str(v)))
                    elif k in (
                        'fingernail_tint_intensity', 'fingernail_metallic', 'fingernail_roughness',
                        'toenail_tint_intensity', 'toenail_metallic', 'toenail_roughness',
                    ):
                        sk.set_editor_property(k, _clamp(v, 0.0, 1.0))
                    else:
                        sk.set_editor_property(k, float(v))
                    skin_dirty = True
                except Exception as exc:
                    _log(f'Skin prop skip {k}: {exc}')
            cur.set_editor_property('skin', sk)
        if 'freckles' in spec and isinstance(spec['freckles'], dict):
            fr = cur.get_editor_property('freckles')
            for k, v in spec['freckles'].items():
                if k == 'mask':
                    enum_v = _enum_by_name(unreal.MetaHumanCharacterFrecklesMask, v, unreal.MetaHumanCharacterFrecklesMask.NONE)
                    fr.set_editor_property('mask', enum_v)
                else:
                    fr.set_editor_property(k, float(v))
                skin_dirty = True
            cur.set_editor_property('freckles', fr)
        if 'accents' in spec and isinstance(spec['accents'], dict):
            ac = cur.get_editor_property('accents')
            for region, vals in spec['accents'].items():
                reg = ac.get_editor_property(region)
                for k, v in vals.items():
                    reg.set_editor_property(k, float(v))
                ac.set_editor_property(region, reg)
                skin_dirty = True
            cur.set_editor_property('accents', ac)
        if skin_dirty:
            sub.commit_skin_settings(self.ch, cur)

        # Seamless full-body fantasy skin tint across ALL face & body skin MIDs via Basecolor Global Multiply
        ft = spec.get('fantasy_tint') or (spec.get('skin') or {}).get('fantasy_tint')
        if isinstance(ft, dict):
            if 'enabled' in ft:
                self.fantasy_tint['enabled'] = bool(ft['enabled'])
            if 'color' in ft and ft['color']:
                self.fantasy_tint['color'] = str(ft['color']).strip()
            if 'intensity' in ft and ft['intensity'] is not None:
                self.fantasy_tint['intensity'] = round(_clamp(ft['intensity'], 0.0, 1.0), 3)
        self._apply_fantasy_skin_tint()
        if skin_dirty and self.outfit_mode == 'underwear':
            self._clear_body_hide_mask()

        self.dirty = True
        if draft:
            yield from self.capture_frame_now(warmup_ticks=1, draft=True)
        else:
            yield from self.capture_frame_now(warmup_ticks=3, settle_sec=0.4 if skin_dirty else 0.0, draft=False)
            if skin_dirty:
                self.schedule_refine((1.8,))

    def apply_eyes_gen(self, spec):
        if not self.ch:
            raise RuntimeError('No active character')
        draft = bool(spec.get('draft', False))
        side_mode = str(spec.get('side', 'both')).strip().lower()
        self._maybe_push_undo(_undo_key_for_spec(f'eyes:{side_mode}', {k: v for k, v in spec.items() if k != 'side'}), is_draft=draft)
        if 'limbal_preset' in spec and spec['limbal_preset']:
            self.limbal_preset = str(spec['limbal_preset'])
        else:
            ir_in = spec.get('iris') if isinstance(spec.get('iris'), dict) else {}
            if any(k in ir_in for k in ('limbal_ring_size', 'limbal_ring_softness', 'limbal_ring_color')):
                self.limbal_preset = 'custom'
        es = self.ch.get_editor_property('eyes_settings')
        sides = ('eye_left', 'eye_right') if side_mode == 'both' else (f'eye_{side_mode}',)
        for side in sides:
            eye = es.get_editor_property(side)
            self._apply_eye_dict_to_struct(eye, spec)
            es.set_editor_property(side, eye)
        _sub().commit_eyes_settings(self.ch, es)
        self.dirty = True
        yield from self.capture_frame_now(warmup_ticks=1 if draft else 3, draft=draft)

    def apply_makeup_gen(self, spec):
        if not self.ch:
            raise RuntimeError('No active character')
        draft = bool(spec.get('draft', False))
        self._maybe_push_undo(_undo_key_for_spec('makeup', spec), is_draft=draft)
        ms = self.ch.get_editor_property('makeup_settings')
        enum_map = {
            'eyes': unreal.MetaHumanCharacterEyeMakeupType,
            'blush': unreal.MetaHumanCharacterBlushMakeupType,
            'lips': unreal.MetaHumanCharacterLipsMakeupType,
        }
        for part in ('foundation', 'eyes', 'blush', 'lips'):
            vals = spec.get(part)
            if not vals:
                continue
            subp = ms.get_editor_property(part)
            for k, v in vals.items():
                try:
                    if k == 'type' and part in enum_map:
                        subp.set_editor_property('type', _enum_by_name(enum_map[part], v, getattr(enum_map[part], 'NONE')))
                    elif isinstance(v, str) and v.startswith('#'):
                        subp.set_editor_property(k, _linear_from_hex(v))
                    elif isinstance(v, bool):
                        subp.set_editor_property(k, v)
                    elif k == 'preset_index':
                        subp.set_editor_property(k, int(v))
                    else:
                        subp.set_editor_property(k, float(v))
                except Exception as exc:
                    _log(f'Makeup prop skip {part}.{k}: {exc}')
            ms.set_editor_property(part, subp)
        _sub().commit_makeup_settings(self.ch, ms)
        self.dirty = True
        yield from self.capture_frame_now(warmup_ticks=1 if draft else 3, draft=draft)

    def apply_teeth_gen(self, spec):
        if not self.ch:
            raise RuntimeError('No active character')
        draft = bool(spec.get('draft', False))
        self._maybe_push_undo(_undo_key_for_spec('teeth', spec), is_draft=draft)
        hm = self.ch.get_editor_property('head_model_settings')
        teeth = hm.get_editor_property('teeth')
        want_show_teeth = None
        jaw_val = None
        for k, v in spec.items():
            if k == 'draft':
                continue
            if k == 'enable_show_teeth_expression':
                want_show_teeth = bool(v)
                continue
            try:
                if isinstance(v, str) and v.startswith('#'):
                    teeth.set_editor_property(k, _linear_from_hex(v))
                elif isinstance(v, bool):
                    teeth.set_editor_property(k, v)
                else:
                    fv = float(v)
                    teeth.set_editor_property(k, fv)
                    if k == 'jaw_open':
                        jaw_val = fv
            except Exception as exc:
                _log(f'Teeth prop skip {k}: {exc}')
        hm.set_editor_property('teeth', teeth)
        _sub().commit_head_model_settings(self.ch, hm)
        self.dirty = True
        face, _body = self._get_mesh_components()
        if want_show_teeth is not None:
            if want_show_teeth:
                if face is not None:
                    self._apply_emote_curves_sync(face, 'show_teeth', jaw_override=max(0.32, jaw_val or 0.36))
                self.current_emote = 'show_teeth'
                self.emote_pos = 0.5
            else:
                self._clear_face_emote_curves(face)
                self.current_emote = 'neutral'
                self.emote_pos = 0.0
            yield from self._pulse_anim_eval_gen(ticks=2 if draft else 3)
        elif jaw_val is not None and self.current_emote == 'show_teeth' and face is not None:
            self._apply_emote_curves_sync(face, 'show_teeth', jaw_override=jaw_val)
            yield from self._pulse_anim_eval_gen(ticks=2 if draft else 3)
        yield from self.capture_frame_now(warmup_ticks=1 if draft else 3, draft=draft)

    # ---------------- Grooms (Hair, Brows, Lashes, Beard, Fantasy Dyes) ----------------

    def _apply_grooms_sync(self, spec, assemble=True):
        """Apply groom slots and/or params in a SINGLE on_edit_preview_collection + assemble_for_preview pass."""
        sub = _sub()
        coll = sub.get_preview_collection(self.ch)
        inst = coll.default_instance
        changed_slot = False
        for slot, item in (spec.get('slots') or {}).items():
            if not item or item == 'None':
                inst.set_single_slot_selection(slot, unreal.MetaHumanPaletteItemKey())
                self.selected_grooms[slot] = 'None'
                changed_slot = True
                continue
            folder = GROOM_FOLDERS.get(slot, slot)
            wi = unreal.load_asset(f'{GROOMS_ROOT}{folder}/{item}')
            if wi is None:
                continue
            found = list(coll.get_item_keys_for_wardrobe_item(wi)) if hasattr(coll, 'get_item_keys_for_wardrobe_item') else []
            key = found[0] if found else coll.try_add_item_from_wardrobe_item(slot, wi)
            inst.set_single_slot_selection(slot, key)
            self.selected_grooms[slot] = item
            changed_slot = True

        changed_params = False
        if spec.get('params'):
            for sel in inst.get_slot_selection_data():
                slot = str(sel.selection.slot_name)
                want = spec['params'].get(slot)
                if not want:
                    continue
                want_lower = {k.lower(): (k, v) for k, v in want.items()}
                ip = unreal.MetaHumanPaletteItemPath(item_key=sel.selection.selected_item)
                for p in inst.get_instance_parameters(item_path=ip):
                    pname = str(p.name)
                    match = want.get(pname)
                    if match is None and pname.lower() in want_lower:
                        match = want_lower[pname.lower()][1]
                    if match is None:
                        continue
                    kind = _param_type_kind(p)
                    try:
                        if kind == 'BOOL':
                            if isinstance(match, str):
                                bval = match.strip().lower() in ('1', 'true', 'yes', 'on')
                            else:
                                bval = bool(match)
                            p.set_bool(value=bval)
                            changed_params = True
                        elif kind == 'COLOR':
                            if isinstance(match, str) and match.startswith('#'):
                                p.set_color(value=_linear_from_hex(match))
                                changed_params = True
                        elif kind == 'FLOAT':
                            if not isinstance(match, bool) and not (isinstance(match, str) and match.startswith('#')):
                                p.set_float(value=float(match))
                                changed_params = True
                    except Exception as exc:
                        _log(f'Groom param skip {slot}.{pname}: {exc}')

        if (changed_slot or changed_params) and assemble:
            face, _body = self._get_mesh_components()
            if face is not None:
                try:
                    face.set_forced_lod(0)
                except Exception:
                    pass
            sub.on_edit_preview_collection(self.ch)
            _assemble_for_preview_sync(self.ch)
            self._ensure_grooms_applied(force_dirty=True)
            self._apply_fantasy_skin_tint()
            if self.outfit_mode == 'underwear':
                self._apply_outfit_visibility_only('underwear')
            else:
                self._apply_outfit_style_sync(self.outfit_style, actor=self.actor, persist_main=False)
        elif (changed_slot or changed_params) and not assemble:
            sub.on_edit_preview_collection(self.ch)
        return changed_slot, changed_params

    def apply_grooms_gen(self, spec):
        if not self.ch:
            raise RuntimeError('No active character')
        draft = bool(spec.get('draft', False)) and not bool(spec.get('slots'))
        # Always pass deterministic undo_key on param edits so release commit matches draft drag key (no duplicate undo!)
        undo_key = None if spec.get('slots') else _undo_key_for_spec('grooms', spec)
        self._maybe_push_undo(undo_key, is_draft=draft)
        self.styling_hair = not draft
        try:
            changed_slot, changed_params = self._apply_grooms_sync(spec)
            if changed_slot:
                for _ in range(3):
                    yield
                self._post_assembly_sync(force_groom_dirty=True, sync_seam=True)
                self._update_face_frame()
                _collect_garbage()
            elif changed_params:
                if not draft:
                    for _ in range(2):
                        yield
                self._post_assembly_sync(force_groom_dirty=(not draft), sync_seam=False)
                self._update_face_frame()
            self.dirty = True
            if draft:
                yield from self.capture_frame_now(warmup_ticks=1, settle_sec=0.0, draft=True)
            else:
                settle = 2.2 if changed_slot else 0.45
                yield from self.capture_frame_now(
                    warmup_ticks=3,
                    settle_sec=settle,
                    draft=False,
                    reinit_grooms=bool(changed_slot or changed_params),
                )
                if changed_slot or changed_params:
                    self.schedule_refine((2.0,))
        finally:
            self.styling_hair = False

    def _read_active_grooms(self):
        active_grooms = {}
        groom_params = {}
        try:
            coll = _sub().get_preview_collection(self.ch)
            inst = coll.default_instance
            for sel in inst.get_slot_selection_data():
                slot = str(sel.selection.slot_name)
                if slot not in GROOM_FOLDERS:
                    continue
                ip = unreal.MetaHumanPaletteItemPath(item_key=sel.selection.selected_item)
                raw_txt = str(ip)
                try:
                    raw_txt += ' ' + str(sel.selection.selected_item.export_text())
                except Exception:
                    raw_txt += ' ' + str(sel.selection.selected_item)
                m_wi = re.search(r'(WI_[A-Za-z0-9_]+)', raw_txt)
                item_name = m_wi.group(1) if m_wi else self.selected_grooms.get(slot, '')
                active_grooms[slot] = item_name
                gp = {}
                try:
                    for p in inst.get_instance_parameters(item_path=ip):
                        pname = str(p.name)
                        kind = _param_type_kind(p)
                        val = None
                        try:
                            if kind == 'FLOAT':
                                val = round(float(p.get_float()), 3)
                            elif kind == 'COLOR':
                                val = _hex_from_linear(p.get_color())
                            elif kind == 'BOOL':
                                val = bool(p.get_bool())
                        except Exception:
                            val = None
                        if val is not None:
                            gp[pname] = val
                except Exception:
                    pass
                groom_params[slot] = gp
        except Exception:
            pass
        return active_grooms, groom_params

    # ---------------- Detailed Body, Bust Shaping, Presets & Outfit Toggle ----------------

    def _constraint_bounds(self, c, unlock=False):
        cmin = float(c.get_editor_property('min_measurement'))
        cmax = float(c.get_editor_property('max_measurement'))
        if unlock:
            cname = str(c.get_editor_property('name'))
            if cname in ('Height', 'Inseam', 'Upper Arm Length', 'Lower Arm Length', 'Neck Length'):
                lo = cmin * 0.88 if cmin >= 0.0 else cmin * 1.12
                hi = cmax * 1.12 if cmax >= 0.0 else cmax * 0.88
                return lo, hi
            lo = cmin * 0.80 if cmin >= 0.0 else cmin * 1.25
            hi = cmax * 1.25 if cmax >= 0.0 else cmax * 0.80
            return lo, hi
        return cmin, cmax

    def _apply_bust_simple_to_constraints(self, constraints, bust_spec, unlock=False):
        for k in ('size', 'lift', 'spacing', 'band'):
            if k in bust_spec and bust_spec[k] is not None:
                self.bust_simple[k] = round(_clamp(bust_spec[k], -1.0, 1.0), 3)

        by_name = {str(c.get_editor_property('name')): c for c in constraints}
        changed = False

        def set_clamped(cname, val):
            nonlocal changed
            c = by_name.get(cname)
            if c is None:
                return None
            lo, hi = self._constraint_bounds(c, unlock=unlock)
            clamped = _clamp(val, lo, hi)
            c.set_editor_property('is_active', True)
            c.set_editor_property('target_measurement', float(clamped))
            changed = True
            return clamped

        # 1. Band / Ribcage -> lean Underbust [0.08..0.18] normalized
        u_norm = 0.13
        if 'Underbust' in by_name:
            cu = by_name['Underbust']
            ulo, uhi = self._constraint_bounds(cu, unlock=False)
            uspan = max(1e-3, uhi - ulo)
            if 'band' in bust_spec:
                u_norm = _clamp(0.13 + self.bust_simple['band'] * 0.05, 0.08, 0.18)
                set_clamped('Underbust', ulo + uspan * u_norm)
            else:
                cur_u = float(cu.get_editor_property('target_measurement'))
                u_norm = _clamp((cur_u - ulo) / uspan, 0.0, 1.0)

        # 2. Size (Cup Fullness) -> natural Chest [0.12..0.38] & Front Interscye (NEVER pushes Fat upward!)
        if 'size' in bust_spec or 'band' in bust_spec:
            sz = self.bust_simple['size']
            if 'Chest' in by_name:
                cc = by_name['Chest']
                clo, chi = self._constraint_bounds(cc, unlock=False)
                c_hi = 0.46 if unlock else 0.38
                c_base = max(0.12, u_norm + 0.03)
                c_norm = _clamp(c_base + 0.08 + sz * 0.12, 0.12, max(c_hi, u_norm + 0.24))
                set_clamped('Chest', clo + (chi - clo) * c_norm)
            if 'Front Interscye Length' in by_name and 'size' in bust_spec:
                cf = by_name['Front Interscye Length']
                flo, fhi = self._constraint_bounds(cf, unlock=False)
                f_norm = _clamp(0.19 + sz * 0.06, 0.12, 0.30)
                set_clamped('Front Interscye Length', flo + (fhi - flo) * f_norm)

        # 3. Lift / Firmness -> Shoulder to Apex (INVERTED: higher lift = smaller cm!)
        if 'lift' in bust_spec and 'Shoulder to Apex' in by_name:
            csa = by_name['Shoulder to Apex']
            slo, shi = self._constraint_bounds(csa, unlock=False)
            lift = self.bust_simple['lift']
            sa_norm = _clamp(0.25 - lift * 0.09, 0.14, 0.36)
            set_clamped('Shoulder to Apex', slo + (shi - slo) * sa_norm)

        # 4. Spacing / Cleavage -> Bust Span
        if 'spacing' in bust_spec and 'Bust Span' in by_name:
            cbs = by_name['Bust Span']
            blo, bhi = self._constraint_bounds(cbs, unlock=False)
            sp = self.bust_simple['spacing']
            bs_norm = _clamp(0.22 + sp * 0.08, 0.12, 0.34)
            set_clamped('Bust Span', blo + (bhi - blo) * bs_norm)

        return changed

    def apply_body_gen(self, spec):
        if not self.ch:
            raise RuntimeError('No active character')
        draft = bool(spec.get('draft', False))
        self._maybe_push_undo(_undo_key_for_spec('body', spec), is_draft=draft)
        if 'unlock_ranges' in spec:
            self.body_unlock_ranges = bool(spec['unlock_ranges'])
        elif 'unlock_body_ranges' in spec:
            self.body_unlock_ranges = bool(spec['unlock_body_ranges'])

        sub = _sub()
        constraints = list(sub.get_body_constraints(self.ch, False))
        changed = False

        # Accept both structured {constraints: {...}} and flat {"Height": 175}
        raw_c = spec.get('constraints') if isinstance(spec.get('constraints'), dict) else spec
        for c in constraints:
            cname = str(c.get_editor_property('name'))
            if cname in raw_c:
                lo, hi = self._constraint_bounds(c, unlock=self.body_unlock_ranges)
                c.set_editor_property('is_active', True)
                c.set_editor_property('target_measurement', float(_clamp(raw_c[cname], lo, hi)))
                changed = True

        if isinstance(spec.get('bust_simple'), dict):
            if self._apply_bust_simple_to_constraints(constraints, spec['bust_simple'], unlock=self.body_unlock_ranges):
                changed = True

        if changed:
            sub.set_body_constraints(self.ch, constraints)
            sub.commit_body_state(self.ch)
            self.dirty = True
            self._post_assembly_sync(force_groom_dirty=False, sync_seam=True)
            self._update_face_frame()
            self._apply_lights_inplace()
            self._rebuild_all_overlay_actors(preserve_cache=True)
        yield from self.capture_frame_now(warmup_ticks=1 if draft else 3, draft=draft)

    def _apply_body_preset_sync(self, preset_id, jitter=0.0, unlock=False):
        pid = str(preset_id or '').strip().lower()
        targets = BODY_PRESET_TARGETS.get(pid)
        if not targets:
            raise ValueError(f'Unknown body preset: {pid}')
        sub = _sub()
        constraints = list(sub.get_body_constraints(self.ch, False))
        rng = random.Random()
        changed = False
        for c in constraints:
            cname = str(c.get_editor_property('name'))
            if cname in targets:
                lo, hi = self._constraint_bounds(c, unlock=unlock)
                norm = targets[cname]
                if jitter > 0.0:
                    norm = _clamp(norm + rng.uniform(-jitter, jitter), 0.02, 0.98)
                c.set_editor_property('is_active', True)
                c.set_editor_property('target_measurement', float(_clamp(lo + (hi - lo) * norm, lo, hi)))
                changed = True
        if changed:
            sub.set_body_constraints(self.ch, constraints)
            sub.commit_body_state(self.ch)
            self._post_assembly_sync(force_groom_dirty=False, sync_seam=True)
            self._update_face_frame()
            self._apply_lights_inplace()
            self._rebuild_all_overlay_actors(preserve_cache=True)
            # Sync UI bust_simple readouts cleanly from calibrated lean preset profile
            ch_t = targets.get('Chest', 0.15)
            ub_t = targets.get('Underbust', 0.11)
            sa_t = targets.get('Shoulder to Apex', 0.25)
            bs_t = targets.get('Bust Span', 0.22)
            self.bust_simple = {
                'size': round(_clamp(((ch_t - ub_t) - 0.10) / 0.12, -1.0, 1.0), 2),
                'lift': round(_clamp((0.25 - sa_t) / 0.09, -1.0, 1.0), 2),
                'spacing': round(_clamp((bs_t - 0.22) / 0.08, -1.0, 1.0), 2),
                'band': round(_clamp((ub_t - 0.13) / 0.05, -1.0, 1.0), 2),
            }
        return changed

    def apply_body_preset_gen(self, preset_id):
        if not self.ch:
            raise RuntimeError('No active character')
        self._maybe_push_undo(None)
        if self._apply_body_preset_sync(preset_id, jitter=0.0, unlock=self.body_unlock_ranges):
            self.dirty = True
            yield
            self._sync_face_body_seam()
            self._update_face_frame()
        yield from self.capture_frame_now(warmup_ticks=3, draft=False)

    def _apply_outfit_visibility_only(self, mode, actor=None):
        """Toggle clothing ChaosClothComponent visibility + body hide mask in-place (0ms, zero hair rebuild!)."""
        target_actor = actor if actor is not None else self.actor
        if not target_actor:
            return
        m = str(mode or 'clothed').strip().lower()
        show_cloth = (m != 'underwear')
        try:
            for comp in target_actor.get_components_by_class(unreal.SceneComponent):
                if comp is None:
                    continue
                cls_n = type(comp).__name__.lower()
                cname = str(comp.get_name()).lower()
                if 'cloth' in cls_n or 'cloth' in cname or 'outfit' in cname or 'garment' in cname:
                    try:
                        comp.set_visibility(show_cloth)
                        comp.set_hidden_in_game(not show_cloth)
                    except Exception:
                        pass
        except Exception as exc:
            _log(f'Outfit visibility toggle note: {exc}')

        if not show_cloth:
            self._clear_body_hide_mask(actor=target_actor)
        else:
            # Restore original body hide mask cull values when returning to Clothed mode
            face, body = self._get_actor_meshes(target_actor)
            cache = getattr(self, '_orig_body_hide_masks', {})
            for comp in (body, face):
                if comp is None:
                    continue
                for mi in range(comp.get_num_materials()):
                    mid = comp.get_material(mi)
                    if mid is None:
                        continue
                    try:
                        mid_key = str(mid.get_path_name())
                    except Exception:
                        mid_key = f'{comp.get_name()}#{mi}'
                    rec = cache.get(mid_key)
                    if rec:
                        try:
                            if rec[0] is not None and hasattr(mid, 'set_texture_parameter_value'):
                                mid.set_texture_parameter_value('HideMaskTexture', rec[0])
                            if hasattr(mid, 'set_scalar_parameter_value'):
                                mid.set_scalar_parameter_value('HideMaskMaxCullValue', float(rec[1]))
                                mid.set_scalar_parameter_value('HideMaskMaxShrinkDistance', float(rec[2]))
                        except Exception:
                            pass

    def _clear_body_hide_mask(self, actor=None):
        """Reset garment hidden-face cull mask on both Body and Face MIDs so underwear mode is seamless."""
        target_actor = actor if actor is not None else self.actor
        face, body = self._get_actor_meshes(target_actor) if target_actor is not None else (None, None)
        if not hasattr(self, '_orig_body_hide_masks'):
            self._orig_body_hide_masks = {}
        try:
            noop_tex = unreal.load_asset(BODY_NOOP_HIDE_TEX_PATH)
            for comp in (body, face):
                if comp is None:
                    continue
                for mi in range(comp.get_num_materials()):
                    mid = comp.get_material(mi)
                    if mid is None:
                        continue
                    try:
                        mid_key = str(mid.get_path_name())
                    except Exception:
                        mid_key = f'{comp.get_name()}#{mi}'
                    if mid_key not in self._orig_body_hide_masks:
                        orig_t = None
                        orig_c = 1.0
                        orig_s = 0.0
                        if hasattr(mid, 'get_texture_parameter_value'):
                            try:
                                orig_t = mid.get_texture_parameter_value('HideMaskTexture')
                            except Exception:
                                pass
                        if hasattr(mid, 'get_scalar_parameter_value'):
                            try:
                                orig_c = float(mid.get_scalar_parameter_value('HideMaskMaxCullValue'))
                            except Exception:
                                pass
                            try:
                                orig_s = float(mid.get_scalar_parameter_value('HideMaskMaxShrinkDistance'))
                            except Exception:
                                pass
                        self._orig_body_hide_masks[mid_key] = (orig_t, orig_c, orig_s)
                    if noop_tex is not None and hasattr(mid, 'set_texture_parameter_value'):
                        try:
                            mid.set_texture_parameter_value('HideMaskTexture', noop_tex)
                        except Exception:
                            pass
                    if hasattr(mid, 'set_scalar_parameter_value'):
                        try:
                            mid.set_scalar_parameter_value('HideMaskMaxCullValue', 0.0)
                            mid.set_scalar_parameter_value('HideMaskMaxShrinkDistance', 0.0)
                        except Exception:
                            pass
        except Exception as exc:
            _log(f'Clear body hide mask note: {exc}')

    def _apply_outfit_sync(self, mode, show_top_underwear=None):
        sub = _sub()
        m = str(mode or 'clothed').strip().lower()
        self.outfit_mode = 'underwear' if m == 'underwear' else 'clothed'
        self._apply_outfit_visibility_only(self.outfit_mode)

        if show_top_underwear is not None:
            sks = self.ch.get_editor_property('skin_settings')
            sk = sks.get_editor_property('skin')
            sk.set_editor_property('show_top_underwear', bool(show_top_underwear))
            sks.set_editor_property('skin', sk)
            sub.commit_skin_settings(self.ch, sks)
            self._apply_fantasy_skin_tint()
            if self.outfit_mode == 'underwear':
                self._clear_body_hide_mask()

    def _normalize_outfit_style(self, spec, base=None):
        """Normalize outfit color/roughness/preset into a clean {preset, color, roughness} dict."""
        out = dict(base if isinstance(base, dict) else DEFAULT_OUTFIT_STYLE)
        if not isinstance(spec, dict):
            return out
        raw_preset = spec.get('preset')
        if raw_preset is not None:
            p = str(raw_preset).strip().lower()
            p = OUTFIT_STYLE_ALIASES.get(p, p)
            if p == 'gold':
                out['preset'] = 'gold'
                out['color'] = '#c49d46'
                out['roughness'] = 0.45
            elif p in OUTFIT_STYLE_MAP:
                pm = OUTFIT_STYLE_MAP[p]
                out['preset'] = p
                out['color'] = pm['color']
                out['roughness'] = pm['roughness']
        if spec.get('color'):
            c = str(spec['color']).strip()
            if not c.startswith('#'):
                c = '#' + c
            if len(c) in (4, 7):
                out['color'] = c.lower()
                if raw_preset is None:
                    matched = next((k for k, v in OUTFIT_STYLE_MAP.items() if v['color'].lower() == out['color']), 'custom')
                    out['preset'] = matched
        if 'roughness' in spec and spec['roughness'] is not None:
            out['roughness'] = round(_clamp(float(spec['roughness']), 0.15, 1.0), 3)
        return out

    def _apply_outfit_style_sync(self, style_spec, actor=None, persist_main=True):
        """Tint ChaosClothComponent MIDs in-place (0ms) for main character or Photo Mode co-stars."""
        target_actor = actor if actor is not None else self.actor
        norm = self._normalize_outfit_style(style_spec, base=self.outfit_style if (target_actor is self.actor) else None)
        if persist_main and (target_actor is self.actor or actor is None):
            self.outfit_style = dict(norm)
        if target_actor is None:
            return norm

        lc = _linear_from_hex(norm['color'])
        rough = float(_clamp(norm.get('roughness', 0.80), 0.15, 1.0))
        mel = getattr(unreal, 'MaterialEditingLibrary', None)
        default_vec_params = (
            'BaseColor', 'Base Color', 'BaseColorTint', 'Base Color Tint',
            'Color', 'Tint', 'ColorTint', 'PrimaryColor', 'FabricColor',
            'ClothColor', 'GarmentColor', 'AlbedoTint', 'DiffuseColor',
            'Basecolor Global Multiply',
        )
        default_scalar_params = (
            'Roughness', 'RoughnessMultiplier', 'RoughnessScale', 'FabricRoughness', 'Roughness Offset',
        )
        try:
            comps = list(target_actor.get_components_by_class(unreal.MeshComponent))
        except Exception:
            comps = []
        for comp in comps:
            if comp is None:
                continue
            cls_n = type(comp).__name__.lower()
            cname = str(comp.get_name()).lower()
            if not ('cloth' in cls_n or 'cloth' in cname or 'outfit' in cname or 'garment' in cname):
                continue
            try:
                n_mats = comp.get_num_materials()
            except Exception:
                continue
            for mi in range(n_mats):
                try:
                    mat = comp.get_material(mi)
                    if mat is None:
                        continue
                    if isinstance(mat, unreal.MaterialInstanceDynamic):
                        mid = mat
                    else:
                        mid = None
                        if hasattr(comp, 'create_dynamic_material_instance'):
                            mid = comp.create_dynamic_material_instance(mi, mat)
                        if mid is None:
                            mid = unreal.MaterialLibrary.create_dynamic_material_instance(_world(), mat)
                            if mid is not None:
                                comp.set_material(mi, mid)
                    if mid is None:
                        continue
                    vec_names = list(default_vec_params)
                    scalar_names = list(default_scalar_params)
                    if mel is not None:
                        try:
                            base_m = mid.get_base_material() if hasattr(mid, 'get_base_material') else mat
                            if base_m is not None:
                                discovered_v = [str(n) for n in (mel.get_vector_parameter_names(base_m) or [])]
                                discovered_s = [str(n) for n in (mel.get_scalar_parameter_names(base_m) or [])]
                                if not self._logged_outfit_params and (discovered_v or discovered_s):
                                    self._logged_outfit_params = True
                                    _log(f'Outfit MID params discovered: vec={discovered_v} scalar={discovered_s}')
                                for vn in discovered_v:
                                    vnl = vn.lower()
                                    if any(tok in vnl for tok in ('color', 'tint', 'albedo', 'diffuse')) and not any(
                                        bad in vnl for bad in ('emissive', 'normal', 'specular', 'sss', 'subsurface', 'fuzz', 'sheen')
                                    ):
                                        if vn not in vec_names:
                                            vec_names.append(vn)
                                for sn in discovered_s:
                                    snl = sn.lower()
                                    if 'rough' in snl and not any(bad in snl for bad in ('min', 'max')):
                                        if sn not in scalar_names:
                                            scalar_names.append(sn)
                        except Exception:
                            pass
                    for vn in vec_names:
                        try:
                            mid.set_vector_parameter_value(vn, lc)
                        except Exception:
                            pass
                    for sn in scalar_names:
                        try:
                            mid.set_scalar_parameter_value(sn, rough)
                        except Exception:
                            pass
                except Exception as exc:
                    _log(f'Outfit MID tint note ({cname}#{mi}): {exc}')
        return norm

    def apply_outfit_style_gen(self, spec):
        if not self.ch:
            raise RuntimeError('No active character')
        draft = bool(spec.get('draft', False))
        actor_id = str(spec.get('actor') or spec.get('cast_id') or spec.get('id') or 'main').strip()
        is_main = (actor_id == 'main' or not self.photo_mode)
        if is_main:
            self._maybe_push_undo(_undo_key_for_spec('outfit_style', spec), is_draft=draft)
            norm = self._apply_outfit_style_sync(spec, actor=self.actor, persist_main=True)
            if self.photo_mode:
                for m in self.photo_cast:
                    if m.get('id') == 'main':
                        m['outfit_style'] = dict(norm)
            self.dirty = True
        else:
            member = next((m for m in self.photo_cast if m['id'] == actor_id), None)
            if member is None:
                raise ValueError(f'Cast member not found: {actor_id}')
            act = self._get_cast_actor(actor_id)
            norm = self._apply_outfit_style_sync(spec, actor=act, persist_main=False)
            member['outfit_style'] = dict(norm)
        yield from self.capture_frame_now(warmup_ticks=1 if draft else 2, draft=draft)

    def apply_outfit_gen(self, body):
        if not self.ch:
            raise RuntimeError('No active character')
        self._maybe_push_undo(None)
        mode = body.get('mode', self.outfit_mode)
        top_u = body.get('show_top_underwear') if 'show_top_underwear' in body else None
        self._apply_outfit_sync(mode, top_u)
        self.dirty = True
        yield
        self._post_assembly_sync(force_groom_dirty=False, sync_seam=True)
        self._update_face_frame()
        yield from self.capture_frame_now(warmup_ticks=3, draft=False)

    # ---------------- State Serialization ----------------

    def get_body_constraints_state(self, ch):
        """Serialize UE 5.9 BodyConstraints with both native bounds and active UI clamp bounds."""
        body_list = []
        try:
            for c in _sub().get_body_constraints(ch, False):
                cname = str(c.get_editor_property('name'))
                cmin_raw = float(c.get_editor_property('min_measurement'))
                cmax_raw = float(c.get_editor_property('max_measurement'))
                ui_lo, ui_hi = self._constraint_bounds(c, unlock=self.body_unlock_ranges)
                body_list.append({
                    'name': cname,
                    'group': BODY_GROUP_MAP.get(cname, 'Other'),
                    'value': round(float(c.get_editor_property('target_measurement')), 2),
                    'min': round(cmin_raw, 2),
                    'max': round(cmax_raw, 2),
                    'ui_min': round(ui_lo, 2),
                    'ui_max': round(ui_hi, 2),
                })
        except Exception:
            pass
        return body_list

    def _read_eye_struct(self, eye_struct):
        iris = eye_struct.get_editor_property('iris')
        pupil = eye_struct.get_editor_property('pupil')
        cornea = eye_struct.get_editor_property('cornea')
        sclera = eye_struct.get_editor_property('sclera')
        try:
            iris_pat = _enum_name(iris.get_editor_property('pattern'))
        except Exception:
            iris_pat = 'IRIS001'
        try:
            iris_rot = round(float(iris.get_editor_property('rotation')), 3)
        except Exception:
            iris_rot = 0.0
        try:
            blend_m = _enum_name(iris.get_editor_property('blend_method'))
        except Exception:
            blend_m = 'STRUCTURAL'
        try:
            limbus_soft = round(float(cornea.get_editor_property('limbus_softness')), 3)
            limbus_col = _hex_from_linear(cornea.get_editor_property('limbus_color'))
        except Exception:
            limbus_soft = 0.09
            limbus_col = '#ffffff'
        return {
            'iris': {
                'iris_pattern': iris_pat,
                'iris_rotation': iris_rot,
                'blend_method': blend_m,
                'primary_color_u': round(float(iris.get_editor_property('primary_color_u')), 3),
                'primary_color_v': round(float(iris.get_editor_property('primary_color_v')), 3),
                'secondary_color_u': round(float(iris.get_editor_property('secondary_color_u')), 3),
                'secondary_color_v': round(float(iris.get_editor_property('secondary_color_v')), 3),
                'color_blend': round(float(iris.get_editor_property('color_blend')), 3),
                'color_blend_softness': round(float(iris.get_editor_property('color_blend_softness')), 3),
                'shadow_details': round(float(iris.get_editor_property('shadow_details')), 3),
                'limbal_ring_size': round(float(iris.get_editor_property('limbal_ring_size')), 3),
                'limbal_ring_softness': round(float(iris.get_editor_property('limbal_ring_softness')), 3),
                'limbal_ring_color': _hex_from_linear(iris.get_editor_property('limbal_ring_color')),
                'global_saturation': round(float(iris.get_editor_property('global_saturation')), 3),
                'global_tint': _hex_from_linear(iris.get_editor_property('global_tint')),
            },
            'pupil': {
                'dilation': round(float(pupil.get_editor_property('dilation')), 3),
                'feather': round(float(pupil.get_editor_property('feather')), 3),
            },
            'cornea': {
                'size': round(float(cornea.get_editor_property('size')), 3),
                'limbus_softness': limbus_soft,
                'limbus_color': limbus_col,
            },
            'sclera': {
                'use_custom_tint': bool(sclera.get_editor_property('use_custom_tint')),
                'tint': _hex_from_linear(sclera.get_editor_property('tint')),
                'vascularity_intensity': round(float(sclera.get_editor_property('vascularity_intensity')), 3),
                'vascularity_coverage': round(float(sclera.get_editor_property('vascularity_coverage')), 3),
            },
        }

    def read_state(self):
        """Serialize the active character's current UE 5.9 properties to JSON for the UI."""
        if not self.ch:
            res = {
                'loaded': False,
                'quality': self.quality,
                'graphics_settings': dict(self.graphics_settings),
                'photo_mode': self.photo_mode,
                'photo': self.read_photo_state(),
            }
            self._last_state_cache = res
            return res
        ch = self.ch
        sks = ch.get_editor_property('skin_settings')
        sk = sks.get_editor_property('skin')
        fr = sks.get_editor_property('freckles')
        ac = sks.get_editor_property('accents')
        accents = {}
        for r in ('scalp', 'forehead', 'nose', 'under_eye', 'cheeks', 'lips', 'chin', 'ears'):
            reg = ac.get_editor_property(r)
            accents[r] = {
                'redness': round(float(reg.get_editor_property('redness')), 3),
                'saturation': round(float(reg.get_editor_property('saturation')), 3),
                'lightness': round(float(reg.get_editor_property('lightness')), 3),
            }

        es = ch.get_editor_property('eyes_settings')
        eye_left = self._read_eye_struct(es.get_editor_property('eye_left'))
        eye_right = self._read_eye_struct(es.get_editor_property('eye_right'))

        ms = ch.get_editor_property('makeup_settings')
        mf = ms.get_editor_property('foundation')
        me = ms.get_editor_property('eyes')
        mb = ms.get_editor_property('blush')
        ml = ms.get_editor_property('lips')

        hm = ch.get_editor_property('head_model_settings')
        tp = hm.get_editor_property('teeth')

        active_grooms, groom_params = self._read_active_grooms()
        body_list = self.get_body_constraints_state(ch)

        try:
            show_top_u = bool(sk.get_editor_property('show_top_underwear'))
        except Exception:
            show_top_u = True
        try:
            nail_col = _hex_from_linear(sk.get_editor_property('fingernail_tint_color'))
        except Exception:
            nail_col = '#520014'
        try:
            nail_int = round(float(sk.get_editor_property('fingernail_tint_intensity')), 3)
        except Exception:
            nail_int = 0.0
        try:
            nail_met = round(float(sk.get_editor_property('fingernail_metallic')), 3)
        except Exception:
            nail_met = 0.0
        try:
            nail_rgh = round(float(sk.get_editor_property('fingernail_roughness')), 3)
        except Exception:
            nail_rgh = 0.5
        show_teeth_expr = (self.current_emote == 'show_teeth')
        try:
            plaque_col = _hex_from_linear(tp.get_editor_property('plaque_color'))
        except Exception:
            plaque_col = '#ffffff'

        foundation_dict = {
            'apply_foundation': bool(mf.get_editor_property('apply_foundation')),
            'color': _hex_from_linear(mf.get_editor_property('color')),
            'intensity': round(float(mf.get_editor_property('intensity')), 3),
            'roughness': round(float(mf.get_editor_property('roughness')), 3),
            'concealer': round(float(mf.get_editor_property('concealer')), 3),
        }

        try:
            body_tex_idx = int(sk.get_editor_property('body_texture_index'))
        except Exception:
            try:
                body_tex_idx = int(sk.get_editor_property('face_texture_index'))
            except Exception:
                body_tex_idx = 0

        state = {
            'loaded': True,
            'name': self.char_name,
            'asset_path': self.char_path,
            'base_preset': self.base_preset,
            'gender': self._current_gender(),
            'dirty': self.dirty,
            'frame_seq': self.frame_seq,
            'hq_seq': self.hq_seq,
            'quality': self.quality,
            'graphics_settings': dict(self.graphics_settings),
            'photo_mode': self.photo_mode,
            'photo': self.read_photo_state(),
            'styling_hair': self.styling_hair,
            'can_undo': len(self.undo_stack) > 0,
            'can_redo': len(self.redo_stack) > 0,
            'outfit': self.outfit_mode,
            'outfit_style': dict(self.outfit_style),
            'emote': self.current_emote,
            'emote_pos': self.emote_pos,
            'cam': dict(self.cam),
            'lights': dict(self.light_cfg),
            'blend_weights': dict(self.blend_weights),
            'sculpt': dict(self.sculpt_values),
            'hotspots': self.projected_hotspots,
            'points': self.projected_points,
            'skin': {
                'u': round(float(sk.get_editor_property('u')), 3),
                'v': round(float(sk.get_editor_property('v')), 3),
                'roughness': round(float(sk.get_editor_property('roughness')), 3),
                'face_texture_index': int(sk.get_editor_property('face_texture_index')),
                'body_texture_index': body_tex_idx,
                'show_top_underwear': show_top_u,
                'fingernail_tint_color': nail_col,
                'fingernail_tint_intensity': nail_int,
                'fingernail_metallic': nail_met,
                'fingernail_roughness': nail_rgh,
                'fantasy_tint': dict(self.fantasy_tint),
            },
            'fantasy_tint': dict(self.fantasy_tint),
            'freckles': {
                'mask': _enum_name(fr.get_editor_property('mask')),
                'density': round(float(fr.get_editor_property('density')), 3),
                'strength': round(float(fr.get_editor_property('strength')), 3),
                'saturation': round(float(fr.get_editor_property('saturation')), 3),
                'tone_shift': round(float(fr.get_editor_property('tone_shift')), 3),
            },
            'accents': accents,
            'eyes': {
                'iris': eye_left['iris'],
                'pupil': eye_left['pupil'],
                'cornea': eye_left['cornea'],
                'sclera': eye_left['sclera'],
                'left': eye_left,
                'right': eye_right,
            },
            'limbal_preset': self.limbal_preset,
            'makeup': {
                'foundation': foundation_dict,
                'eyes': {
                    'type': _enum_name(me.get_editor_property('type')),
                    'primary_color': _hex_from_linear(me.get_editor_property('primary_color')),
                    'secondary_color': _hex_from_linear(me.get_editor_property('secondary_color')),
                    'opacity': round(float(me.get_editor_property('opacity')), 3),
                    'roughness': round(float(me.get_editor_property('roughness')), 3),
                    'metalness': round(float(me.get_editor_property('metalness')), 3),
                },
                'blush': {
                    'type': _enum_name(mb.get_editor_property('type')),
                    'color': _hex_from_linear(mb.get_editor_property('color')),
                    'intensity': round(float(mb.get_editor_property('intensity')), 3),
                    'roughness': round(float(mb.get_editor_property('roughness')), 3),
                },
                'lips': {
                    'type': _enum_name(ml.get_editor_property('type')),
                    'color': _hex_from_linear(ml.get_editor_property('color')),
                    'opacity': round(float(ml.get_editor_property('opacity')), 3),
                    'roughness': round(float(ml.get_editor_property('roughness')), 3),
                    'metalness': round(float(ml.get_editor_property('metalness')), 3),
                },
            },
            'teeth': {
                'tooth_length': round(float(tp.get_editor_property('tooth_length')), 3),
                'tooth_spacing': round(float(tp.get_editor_property('tooth_spacing')), 3),
                'upper_shift': round(float(tp.get_editor_property('upper_shift')), 3),
                'lower_shift': round(float(tp.get_editor_property('lower_shift')), 3),
                'overbite': round(float(tp.get_editor_property('overbite')), 3),
                'overjet': round(float(tp.get_editor_property('overjet')), 3),
                'worn_down': round(float(tp.get_editor_property('worn_down')), 3),
                'polycanine': round(float(tp.get_editor_property('polycanine')), 3),
                'receding_gums': round(float(tp.get_editor_property('receding_gums')), 3),
                'narrowness': round(float(tp.get_editor_property('narrowness')), 3),
                'variation': round(float(tp.get_editor_property('variation')), 3),
                'jaw_open': round(float(tp.get_editor_property('jaw_open')), 3),
                'plaque_amount': round(float(tp.get_editor_property('plaque_amount')), 3),
                'teeth_color': _hex_from_linear(tp.get_editor_property('teeth_color')),
                'gum_color': _hex_from_linear(tp.get_editor_property('gum_color')),
                'plaque_color': plaque_col,
                'enable_show_teeth_expression': show_teeth_expr,
            },
            'grooms': active_grooms,
            'groom_params': groom_params,
            'body': body_list,
            'body_unlock_ranges': self.body_unlock_ranges,
            'unlock_body_ranges': self.body_unlock_ranges,
            'bust_simple': dict(self.bust_simple),
            'overlays': copy.deepcopy(self.overlays),
        }
        self._last_state_cache = state
        return state

    # ---------------- Shareable Face Codes ----------------

    def export_share_code(self):
        if not self.ch:
            raise RuntimeError('No active character')
        snap = self._capture_snapshot()
        fcb = _pack_face_coeffs_b64(snap.get('face_coeffs', []))
        el = snap['eyes']['left']
        er = snap['eyes']['right']
        eyes_compact = {'both': el} if el == er else {'left': el, 'right': er}
        payload = {
            'v': 3,
            'name': self.char_name,
            'creator': self.get_creator(),
            'preset': self.base_preset,
            'base_preset': self.base_preset,
            'fcb': fcb,
            'skin': snap.get('skin', {}),
            'fantasy_tint': snap.get('fantasy_tint', {}),
            'freckles': snap.get('freckles', {}),
            'accents': snap.get('accents', {}),
            'eyes': eyes_compact,
            'limbal_preset': self.limbal_preset,
            'makeup': snap.get('makeup', {}),
            'teeth': snap.get('teeth', {}),
            'grooms': snap.get('grooms', {}),
            'groom_params': snap.get('groom_params', {}),
            'body': snap.get('body', {}),
            'body_unlock_ranges': bool(self.body_unlock_ranges),
            'bust_simple': dict(self.bust_simple),
            'outfit': snap.get('outfit', 'clothed'),
            'outfit_style': dict(self.outfit_style),
        }
        code = encode_face_code(payload)
        return {'code': code, 'length': len(code), 'name': self.char_name, 'creator': self.get_creator()}

    def _cache_share_code_file(self, char_dir):
        """Cache latest Face Code in char_dir/share_code.txt so Gallery zip exports always include share_code.txt."""
        if not self.ch or not char_dir:
            return ''
        try:
            code = self.export_share_code()['code']
            os.makedirs(char_dir, exist_ok=True)
            with open(os.path.join(char_dir, 'share_code.txt'), 'w', encoding='utf-8') as fh:
                fh.write(code + '\n')
            return code
        except Exception:
            return ''

    def import_share_code_gen(self, code_str, custom_name=None):
        """Single-pass Face Code import: ALWAYS allocates unique folder, respects embedded name, assembles ONCE."""
        data = decode_face_code(code_str)
        raw_name = (str(custom_name).strip() if custom_name is not None else '') or str(data.get('name') or '').strip() or 'SharedFace'
        safe = _allocate_unique_char_name(raw_name)
        preset = str(data.get('base_preset') or data.get('preset') or 'Vivian').strip() or 'Vivian'

        folder = f'{CHARS_ROOT}{safe}'
        asset_path = f'{folder}/MHC_{safe}'
        eal = _eal()
        sub = _sub()

        try:
            self._set_progress(f'Importing Face Code into {safe}...', 15)
            src = PRESETS_ROOT + preset
            actual_preset = preset
            if not eal.does_asset_exist(src):
                src = PRESETS_ROOT + 'Vivian'
                actual_preset = 'Vivian'
            eal.make_directory(folder)
            dup = eal.duplicate_asset(src, asset_path)
            if dup is None:
                raise RuntimeError(f'Could not duplicate preset {actual_preset}')

            self._close_current()
            if not sub.try_add_object_to_edit(dup):
                raise RuntimeError(f'Could not open {asset_path} for editing')
            self.ch = dup
            self.char_path = asset_path
            self.char_name = safe
            self.base_preset = actual_preset
            self.sculpt_values = {}
            self.sculpt_eff = {}
            self.blend_weights = {actual_preset: 100.0}
            self.bust_simple = {'size': 0.0, 'lift': 0.0, 'spacing': 0.0, 'band': 0.0}
            self.fantasy_tint = {'enabled': False, 'color': '#ffffff', 'intensity': 0.65}
            self.outfit_style = self._normalize_outfit_style(data.get('outfit_style'))
            self.limbal_preset = str(data.get('limbal_preset') or 'natural')
            self.body_unlock_ranges = bool(data.get('body_unlock_ranges', False))
            self.undo_stack = []
            self.redo_stack = []
            self._drag_undo_key = None
            self.dirty = True
            self.selected_grooms = {}

            bs_in = data.get('bust_simple')
            if isinstance(bs_in, dict):
                for bk in ('size', 'lift', 'spacing', 'band'):
                    if bk in bs_in:
                        self.bust_simple[bk] = round(_clamp(bs_in[bk], -1.0, 1.0), 3)

            ft_in = data.get('fantasy_tint') or (data.get('skin') or {}).get('fantasy_tint')
            if isinstance(ft_in, dict):
                self.fantasy_tint = {
                    'enabled': bool(ft_in.get('enabled', False)),
                    'color': str(ft_in.get('color') or '#ffffff'),
                    'intensity': round(_clamp(ft_in.get('intensity', 0.65), 0.0, 1.0), 3),
                }

            self._set_progress('Applying imported facial genetics...', 42)
            # 1. Face model coefficients
            coeffs = []
            if data.get('fcb'):
                try:
                    coeffs = _unpack_face_coeffs_b64(data['fcb'])
                except Exception as exc:
                    _log(f'Face code fcb unpack note: {exc}')
            if not coeffs:
                coeffs = data.get('fc') or data.get('face_coeffs') or []
            if coeffs:
                try:
                    sub.set_face_model_coefficients(self.ch, [float(x) for x in coeffs])
                    sub.commit_face_state(self.ch)
                except Exception as exc:
                    _log(f'Import face coeffs note: {exc}')

            # 2. Skin / Freckles / Accents
            sk_d = data.get('skin') or {}
            fr_d = data.get('freckles') or {}
            ac_d = data.get('accents') or {}
            if sk_d or fr_d or ac_d:
                cur = self.ch.get_editor_property('skin_settings')
                if sk_d:
                    sk = cur.get_editor_property('skin')
                    for k, v in sk_d.items():
                        if k == 'fantasy_tint':
                            continue
                        try:
                            if k in ('face_texture_index', 'body_texture_index'):
                                sk.set_editor_property(k, int(v))
                            elif k == 'show_top_underwear':
                                sk.set_editor_property(k, bool(v))
                            elif isinstance(v, str) and v.startswith('#'):
                                sk.set_editor_property(k, _linear_from_hex(v))
                            else:
                                sk.set_editor_property(k, float(v))
                        except Exception:
                            pass
                    cur.set_editor_property('skin', sk)
                if fr_d:
                    fr = cur.get_editor_property('freckles')
                    for k, v in fr_d.items():
                        try:
                            if k == 'mask':
                                fr.set_editor_property('mask', _enum_by_name(unreal.MetaHumanCharacterFrecklesMask, v, unreal.MetaHumanCharacterFrecklesMask.NONE))
                            else:
                                fr.set_editor_property(k, float(v))
                        except Exception:
                            pass
                    cur.set_editor_property('freckles', fr)
                if ac_d:
                    ac = cur.get_editor_property('accents')
                    for reg_name, vals in ac_d.items():
                        try:
                            reg = ac.get_editor_property(reg_name)
                            for k, v in vals.items():
                                reg.set_editor_property(k, float(v))
                            ac.set_editor_property(reg_name, reg)
                        except Exception:
                            pass
                    cur.set_editor_property('accents', ac)
                sub.commit_skin_settings(self.ch, cur)

            # 3. Eyes
            raw_eyes = data.get('eyes') or {}
            if 'both' in raw_eyes:
                eyes_norm = {'left': raw_eyes['both'], 'right': raw_eyes['both']}
            else:
                eyes_norm = raw_eyes
            if eyes_norm:
                es = self.ch.get_editor_property('eyes_settings')
                el = es.get_editor_property('eye_left')
                self._apply_eye_dict_to_struct(el, eyes_norm.get('left') or eyes_norm)
                es.set_editor_property('eye_left', el)
                er = es.get_editor_property('eye_right')
                self._apply_eye_dict_to_struct(er, eyes_norm.get('right') or eyes_norm)
                es.set_editor_property('eye_right', er)
                sub.commit_eyes_settings(self.ch, es)

            # 4. Makeup
            mk_d = data.get('makeup') or {}
            if mk_d:
                ms = self.ch.get_editor_property('makeup_settings')
                enum_map = {
                    'eyes': unreal.MetaHumanCharacterEyeMakeupType,
                    'blush': unreal.MetaHumanCharacterBlushMakeupType,
                    'lips': unreal.MetaHumanCharacterLipsMakeupType,
                }
                for part in ('foundation', 'eyes', 'blush', 'lips'):
                    vals = mk_d.get(part)
                    if not vals:
                        continue
                    subp = ms.get_editor_property(part)
                    for k, v in vals.items():
                        try:
                            if k == 'type' and part in enum_map:
                                subp.set_editor_property('type', _enum_by_name(enum_map[part], v, getattr(enum_map[part], 'NONE')))
                            elif isinstance(v, str) and v.startswith('#'):
                                subp.set_editor_property(k, _linear_from_hex(v))
                            elif isinstance(v, bool):
                                subp.set_editor_property(k, v)
                            elif k == 'preset_index':
                                subp.set_editor_property(k, int(v))
                            else:
                                subp.set_editor_property(k, float(v))
                        except Exception:
                            pass
                    ms.set_editor_property(part, subp)
                sub.commit_makeup_settings(self.ch, ms)

            # 5. Teeth
            td = data.get('teeth') or {}
            if td:
                hm = self.ch.get_editor_property('head_model_settings')
                teeth = hm.get_editor_property('teeth')
                for k, v in td.items():
                    if k == 'enable_show_teeth_expression':
                        continue
                    try:
                        if isinstance(v, str) and v.startswith('#'):
                            teeth.set_editor_property(k, _linear_from_hex(v))
                        elif isinstance(v, bool):
                            teeth.set_editor_property(k, v)
                        else:
                            teeth.set_editor_property(k, float(v))
                    except Exception:
                        pass
                hm.set_editor_property('teeth', teeth)
                sub.commit_head_model_settings(self.ch, hm)

            # 6. Body constraints
            bd = data.get('body') or {}
            if bd:
                constraints = list(sub.get_body_constraints(self.ch, False))
                changed_b = False
                for c in constraints:
                    cname = str(c.get_editor_property('name'))
                    if cname in bd:
                        c.set_editor_property('is_active', True)
                        c.set_editor_property('target_measurement', float(bd[cname]))
                        changed_b = True
                if changed_b:
                    sub.set_body_constraints(self.ch, constraints)
                    sub.commit_body_state(self.ch)

            # 7. Grooms (slots applied BEFORE single spawn+assemble pass; params applied AFTER build)
            want_grooms = data.get('grooms')
            want_params = data.get('groom_params') or {}
            if isinstance(want_grooms, dict):
                slots_to_set = {slot: (want_grooms.get(slot) or 'None') for slot in GROOM_FOLDERS.keys()}
                self._apply_grooms_sync({'slots': slots_to_set, 'params': {}}, assemble=False)

            # 8. SINGLE spawn + assemble pass!
            self._set_progress('Building imported character...', 72)
            self.styling_hair = True
            self.actor = sub.spawn_meta_human_actor(self.ch, True)
            for _ in range(3):
                yield
            try:
                _assemble_for_preview_sync(self.ch)
            except Exception as exc:
                _log(f'Import assemble note: {exc}')
            for _ in range(3):
                yield
            if want_params:
                try:
                    self._apply_grooms_sync({'slots': {}, 'params': want_params}, assemble=False)
                except Exception as exc:
                    _log(f'Import groom params note: {exc}')

            self._detect_outfit_state()
            want_outfit = str(data.get('outfit') or 'clothed').strip().lower()
            if want_outfit in ('clothed', 'underwear'):
                self.outfit_mode = want_outfit
                self._apply_outfit_visibility_only(self.outfit_mode, actor=self.actor)
            self._apply_edit_studio_backdrop_sync()
            self._post_assembly_sync(force_groom_dirty=True, sync_seam=True)
            self._update_face_frame()
            self._apply_lights_inplace()
            self._classify_landmarks()

            self._set_progress('Rendering studio portrait...', 90)
            yield from self.capture_frame_now(warmup_ticks=4, settle_sec=2.4, draft=False, reinit_grooms=True)

            char_dir = os.path.join(CHARS_FS, self.char_name)
            os.makedirs(char_dir, exist_ok=True)
            if data.get('creator'):
                self._write_char_meta(char_dir, creator=data['creator'], base_preset=actual_preset)
            else:
                self._write_char_meta(char_dir, base_preset=actual_preset)
            self.save_current()
            self.starter_png = self.latest_png
            self.starter_mime = self.latest_mime
            self.starter_snapshot = self._capture_snapshot()
            self.schedule_refine((2.0,))
        finally:
            self.styling_hair = False
            self._set_progress('Ready', 100)

    # ---------------- Save / Export / Import / Library ----------------

    def _png_to_jpeg_bytes(self, png_path):
        try:
            from PIL import Image
            buf = io.BytesIO()
            im = Image.open(png_path).convert('RGB')
            im.thumbnail((448, 560))
            im.save(buf, format='JPEG', quality=80)
            return buf.getvalue()
        except Exception:
            pass
        try:
            tmp_jpg = os.path.join(TMP_DIR, 'export_thumb.jpg')
            ps_png = png_path.replace("'", "''")
            ps_jpg = tmp_jpg.replace("'", "''")
            ps = (
                "Add-Type -AssemblyName System.Drawing;"
                f"$img=[System.Drawing.Image]::FromFile('{ps_png}');"
                "$bmp=New-Object System.Drawing.Bitmap(448,560);"
                "$g=[System.Drawing.Graphics]::FromImage($bmp);"
                "$g.InterpolationMode=[System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic;"
                "$g.DrawImage($img,0,0,448,560);"
                "$enc=[System.Drawing.Imaging.ImageCodecInfo]::GetImageEncoders()|Where-Object{$_.MimeType -eq 'image/jpeg'}|Select-Object -First 1;"
                "$ep=New-Object System.Drawing.Imaging.EncoderParameters(1);"
                "$ep.Param[0]=New-Object System.Drawing.Imaging.EncoderParameter([System.Drawing.Imaging.Encoder]::Quality,[long]80);"
                f"$bmp.Save('{ps_jpg}',$enc,$ep);"
                "$g.Dispose();$bmp.Dispose();$img.Dispose();"
            )
            subprocess.run(
                ['powershell', '-NoProfile', '-Command', ps],
                timeout=8, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            if os.path.exists(tmp_jpg):
                return open(tmp_jpg, 'rb').read()
        except Exception:
            pass
        return None

    def get_creator(self):
        if os.path.exists(PROFILE_FILE):
            try:
                data = json.load(open(PROFILE_FILE, encoding='utf-8'))
                return _clean_creator(data.get('creator', ''))
            except Exception:
                pass
        return ''

    def set_creator(self, raw):
        name = _clean_creator(raw)
        with open(PROFILE_FILE, 'w', encoding='utf-8') as fh:
            json.dump({'creator': name}, fh, indent=2)
        return {'creator': name}

    def _write_char_meta(self, char_dir, creator=None, notes='', base_preset=None, outfit_style=None):
        meta_fp = os.path.join(char_dir, 'meta.json')
        meta = {}
        if os.path.exists(meta_fp):
            try:
                meta = json.load(open(meta_fp, encoding='utf-8'))
            except Exception:
                meta = {}
        if creator is not None:
            meta['creator'] = _clean_creator(creator)
        elif 'creator' not in meta and self.get_creator():
            meta['creator'] = self.get_creator()
        if notes:
            meta['notes'] = notes.strip()
        if base_preset:
            meta['base_preset'] = str(base_preset).strip()
        if isinstance(outfit_style, dict):
            meta['outfit_style'] = self._normalize_outfit_style(outfit_style)
        if self.char_name and os.path.normcase(os.path.abspath(char_dir)) == os.path.normcase(os.path.abspath(os.path.join(CHARS_FS, self.char_name))):
            meta['base_preset'] = self.base_preset
            meta['fantasy_tint'] = dict(self.fantasy_tint)
            meta['outfit_style'] = dict(self.outfit_style)
            meta['body_unlock_ranges'] = bool(self.body_unlock_ranges)
            meta['bust_simple'] = dict(self.bust_simple)
            meta['limbal_preset'] = self.limbal_preset
        meta['updated_at'] = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
        with open(meta_fp, 'w', encoding='utf-8') as fh:
            json.dump(meta, fh, indent=2)
        return meta

    def save_current(self):
        if not self.ch:
            raise RuntimeError('No active character')
        _eal().save_loaded_asset(self.ch, only_if_is_dirty=False)
        char_dir = os.path.join(CHARS_FS, self.char_name)
        os.makedirs(char_dir, exist_ok=True)
        self._save_preview_thumb(char_dir, force=True)
        if self.overlays:
            self._save_overlays_meta()
        self._write_char_meta(char_dir)
        self._cache_share_code_file(char_dir)
        self.dirty = False
        return {'saved': True, 'name': self.char_name}

    def export_zip(self, name=None, notes='', creator_override=None):
        if creator_override is not None:
            self.set_creator(creator_override)
        creator = self.get_creator()
        share_code = ''
        if self.ch and (not name or name == self.char_name):
            self.save_current()
            target = self.char_name
            asset_path = self.char_path
            try:
                share_code = self.export_share_code()['code']
            except Exception:
                share_code = ''
        else:
            target = _safe_name(name)
            char_dir_probe = os.path.join(CHARS_FS, target)
            ufn = _find_char_uasset(char_dir_probe, target)
            ubase = os.path.splitext(ufn)[0] if ufn else f'MHC_{target}'
            asset_path = f'{CHARS_ROOT}{target}/{ubase}'
        char_dir = os.path.join(CHARS_FS, target)
        if not os.path.isdir(char_dir):
            raise RuntimeError(f'Saved character folder not found: {target}')

        # For Gallery exports, load cached share_code.txt if present so zip always includes share_code.txt!
        if not share_code:
            sc_fp = os.path.join(char_dir, 'share_code.txt')
            if os.path.isfile(sc_fp):
                try:
                    share_code = open(sc_fp, encoding='utf-8').read().strip()
                except Exception:
                    share_code = ''

        meta_fp = os.path.join(char_dir, 'meta.json')
        if creator_override is None and not creator and os.path.exists(meta_fp):
            try:
                creator = _clean_creator(json.load(open(meta_fp, encoding='utf-8')).get('creator', ''))
            except Exception:
                pass
        if creator_override is not None:
            self._write_char_meta(char_dir, creator=creator, notes=notes)
        elif creator or notes:
            self._write_char_meta(char_dir, creator=creator, notes=notes)

        c_slug = _safe_creator_slug(creator)
        zip_name = f'{c_slug}_{target}_CanvasFace.zip' if c_slug else f'{target}_CanvasFace.zip'
        zip_path = os.path.join(EXPORTS_DIR, zip_name)
        manifest = {
            'format': 'canvas_face_export_v3',
            'app_version': APP_VERSION,
            'creator': creator,
            'character': target,
            'ue_version': '5.9',
            'asset_path': asset_path,
            'exported_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
            'notes': (notes or '').strip(),
            'has_overlays': os.path.exists(os.path.join(char_dir, 'overlays.json')),
            'has_share_code': bool(share_code),
        }
        with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            zf.writestr('manifest.json', json.dumps(manifest, indent=2))
            if share_code:
                zf.writestr('share_code.txt', share_code + '\n')
            for root, _dirs, files in os.walk(char_dir):
                for fn in files:
                    if fn.lower() == 'share_code.txt' and share_code:
                        continue
                    fp = os.path.join(root, fn)
                    rel = os.path.relpath(fp, char_dir)
                    if fn.lower() == 'preview.png':
                        jpg_bytes = self._png_to_jpeg_bytes(fp)
                        if jpg_bytes:
                            zf.writestr(os.path.join(target, 'preview.jpg'), jpg_bytes)
                            continue
                        if os.path.getsize(fp) > 350_000:
                            continue
                    zf.write(fp, os.path.join(target, rel))
        size_mb = round(os.path.getsize(zip_path) / (1024 * 1024), 2)
        try:
            with open(os.path.join(TMP_DIR, 'reveal_export.txt'), 'w', encoding='utf-8') as rf:
                rf.write(zip_path)
        except Exception:
            pass
        return {
            'zip_path': zip_path,
            'filename': os.path.basename(zip_path),
            'creator': creator,
            'size_mb': size_mb,
            'fits_discord': size_mb <= 9.5,
        }

    def import_zip_bytes(self, raw_bytes):
        if len(raw_bytes) > MAX_UPLOAD_BYTES:
            raise PayloadTooLargeError('Zip exceeds 50 MB upload limit')
        tmp = tempfile.mkdtemp(prefix='cfs_imp_')
        try:
            tmp_canonical = os.path.realpath(tmp)
            tmp_prefix = tmp_canonical + os.sep
            try:
                zf_ctx = zipfile.ZipFile(io.BytesIO(raw_bytes), 'r')
            except zipfile.BadZipFile as exc:
                raise ValueError('Invalid zip archive') from exc

            with zf_ctx as zf:
                infos = zf.infolist()
                declared_total = 0
                validated = []
                for info in infos:
                    raw_fn = info.filename or ''
                    if '\x00' in raw_fn or ':' in raw_fn or raw_fn.startswith(('/', '\\')) or os.path.isabs(raw_fn):
                        raise ValueError(f'Unsafe zip path rejected: {raw_fn}')
                    mode_bits = (info.external_attr >> 16) & 0o170000
                    if stat.S_ISLNK(mode_bits):
                        raise ValueError(f'Symlink entry rejected in zip: {raw_fn}')
                    norm = raw_fn.replace('\\', '/')
                    raw_parts = norm.split('/')
                    if any(seg == '..' for seg in raw_parts):
                        raise ValueError(f'Path traversal rejected in zip: {raw_fn}')
                    parts = [seg for seg in raw_parts if seg and seg != '.']
                    if not parts:
                        continue
                    target_fp = os.path.realpath(os.path.join(tmp_canonical, *parts))
                    if target_fp != tmp_canonical and not target_fp.startswith(tmp_prefix):
                        raise ValueError(f'Escaping zip entry rejected: {raw_fn}')
                    declared_total += max(0, int(info.file_size or 0))
                    if declared_total > MAX_UNCOMPRESSED_BYTES:
                        raise ValueError('Zip archive exceeds 150 MB uncompressed limit')
                    if not info.is_dir():
                        ext = os.path.splitext(parts[-1])[1].lower()
                        if ext not in ALLOWED_IMPORT_EXTS:
                            continue
                        validated.append((info, target_fp))

                extracted_bytes = 0
                for info, target_fp in validated:
                    os.makedirs(os.path.dirname(target_fp), exist_ok=True)
                    with zf.open(info, 'r') as src_f, open(target_fp, 'wb') as dst_f:
                        while True:
                            chunk = src_f.read(65536)
                            if not chunk:
                                break
                            extracted_bytes += len(chunk)
                            if extracted_bytes > MAX_UNCOMPRESSED_BYTES:
                                raise ValueError('Zip archive exceeds 150 MB uncompressed limit')
                            dst_f.write(chunk)

            uassets = []
            manifests = []
            for root, _dirs, files in os.walk(tmp):
                for fn in files:
                    fnl = fn.lower()
                    if fnl.endswith('.uasset'):
                        uassets.append(os.path.join(root, fn))
                    elif fnl == 'manifest.json':
                        manifests.append(os.path.join(root, fn))
            if not uassets:
                raise ValueError('No character file was found inside that .zip. Please choose a Canvas Face Studio character .zip.')
            uassets.sort(key=lambda p: (-os.path.getsize(p), os.path.basename(p).lower()))
            main_uasset = uassets[0]
            base_name = os.path.splitext(os.path.basename(main_uasset))[0]
            char_name = re.sub(r'^MHC_', '', base_name)
            creator = ''
            notes = ''
            # Support both root manifest.json and nested top-level folder manifest.json
            manifests.sort(key=lambda p: (len(os.path.relpath(p, tmp).split(os.sep)), p))
            if manifests:
                try:
                    mdata = json.load(open(manifests[0], encoding='utf-8'))
                    if mdata.get('character'):
                        char_name = mdata['character']
                    creator = _clean_creator(mdata.get('creator', ''))
                    notes = (mdata.get('notes') or '').strip()
                except Exception:
                    pass
            char_name = _safe_name(char_name)
            dest = os.path.join(CHARS_FS, char_name)
            if os.path.exists(dest):
                if creator:
                    existing_creator = ''
                    emf = os.path.join(dest, 'meta.json')
                    if os.path.exists(emf):
                        try:
                            existing_creator = _clean_creator(json.load(open(emf, encoding='utf-8')).get('creator', ''))
                        except Exception:
                            pass
                    if existing_creator and existing_creator.lower() != creator.lower():
                        c_slug = _safe_creator_slug(creator)
                        if c_slug:
                            cand = _safe_name(f'{char_name}_{c_slug}')
                            if not os.path.exists(os.path.join(CHARS_FS, cand)):
                                char_name = cand
                                dest = os.path.join(CHARS_FS, char_name)
                if os.path.exists(dest):
                    base_cn = char_name
                    idx = 2
                    while os.path.exists(os.path.join(CHARS_FS, f'{base_cn}_{idx}')):
                        idx += 1
                    char_name = f'{base_cn}_{idx}'
                    dest = os.path.join(CHARS_FS, char_name)

            os.makedirs(dest, exist_ok=True)
            src_dir = os.path.dirname(main_uasset)
            for fn in os.listdir(src_dir):
                if os.path.splitext(fn)[1].lower() not in ALLOWED_IMPORT_EXTS:
                    continue
                s = os.path.join(src_dir, fn)
                d = os.path.join(dest, fn)
                if os.path.isfile(s):
                    shutil.copy2(s, d)
            if creator or notes:
                self._write_char_meta(dest, creator=creator, notes=notes)

            ar = unreal.AssetRegistryHelpers.get_asset_registry()
            ar.scan_paths_synchronous([f'{CHARS_ROOT}{char_name}'], True)
            imported_asset = f'{CHARS_ROOT}{char_name}/{base_name}'
            desired_base = f'MHC_{char_name}'
            desired_asset = f'{CHARS_ROOT}{char_name}/{desired_base}'
            asset_path = imported_asset

            if base_name != desired_base:
                eal = _eal()
                try:
                    if eal.does_asset_exist(imported_asset) and not eal.does_asset_exist(desired_asset):
                        renamed = eal.rename_asset(imported_asset, desired_asset)
                        if renamed:
                            asset_path = desired_asset
                            old_fp = os.path.join(dest, f'{base_name}.uasset')
                            if os.path.exists(old_fp) and os.path.getsize(old_fp) < 8192:
                                try:
                                    eal.delete_asset(imported_asset)
                                except Exception:
                                    pass
                        else:
                            dup = eal.duplicate_asset(imported_asset, desired_asset)
                            if dup is not None:
                                eal.save_loaded_asset(dup, only_if_is_dirty=True)
                                asset_path = desired_asset
                                try:
                                    eal.delete_asset(imported_asset)
                                except Exception:
                                    pass
                except Exception as exc:
                    _log(f'Imported asset rename note ({imported_asset} -> {desired_asset}): {exc}')

            return {'imported': True, 'name': char_name, 'creator': creator, 'asset_path': asset_path}
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def open_library_folder(self):
        os.makedirs(CHARS_FS, exist_ok=True)
        with open(os.path.join(TMP_DIR, 'reveal_export.txt'), 'w', encoding='utf-8') as rf:
            rf.write(f'FOLDER|{CHARS_FS}')
        return {'ok': True}

    def list_saved_characters(self):
        out = []
        if not os.path.isdir(CHARS_FS):
            return out
        for entry in sorted(os.listdir(CHARS_FS)):
            d = os.path.join(CHARS_FS, entry)
            if not os.path.isdir(d):
                continue
            main_fn = _find_char_uasset(d, entry)
            if not main_fn:
                continue
            fp = os.path.join(d, main_fn)
            base = os.path.splitext(main_fn)[0]
            has_preview = os.path.exists(os.path.join(d, 'preview.png')) or os.path.exists(os.path.join(d, 'preview.jpg'))
            creator = ''
            notes = ''
            meta_fp = os.path.join(d, 'meta.json')
            if os.path.exists(meta_fp):
                try:
                    md = json.load(open(meta_fp, encoding='utf-8'))
                    creator = _clean_creator(md.get('creator', ''))
                    notes = (md.get('notes') or '').strip()
                except Exception:
                    pass
            out.append({
                'name': entry,
                'creator': creator,
                'notes': notes,
                'asset_path': f'{CHARS_ROOT}{entry}/{base}',
                'size_mb': round(os.path.getsize(fp) / (1024 * 1024), 1),
                'updated': time.strftime('%d %b %H:%M', time.localtime(os.path.getmtime(fp))),
                'mtime': os.path.getmtime(fp),
                'has_preview': has_preview,
            })
        out.sort(key=lambda x: -x['mtime'])
        return out


ENGINE = StudioEngine()
JOB_QUEUE = CoalescingJobQueue()
ACTIVE_GEN = None
ACTIVE_RES = None
BOOT_TICKS = 0
TICK_HANDLE = None
SERVER = None
HAS_CLIENT = False
LAST_CLIENT_SEEN = 0.0
LAST_ACTIVITY_TIME = time.time()
WINDOW_CLOSED_AT = None
SHUTTING_DOWN = False
_IN_SLATE_TICK = False


def _trigger_ue_exit():
    global SHUTTING_DOWN
    if SHUTTING_DOWN:
        return
    SHUTTING_DOWN = True
    try:
        if ENGINE.ch and ENGINE.dirty:
            ENGINE.save_current()
    except Exception:
        pass
    try:
        unreal.SystemLibrary.execute_console_command(_world(), 'QUIT_EDITOR')
    except Exception:
        pass

    def _fallback_exit():
        time.sleep(5.0)
        os._exit(0)

    threading.Thread(target=_fallback_exit, daemon=True).start()


def _superseded_state():
    st = ENGINE.read_slim_draft_state()
    st['coalesced'] = True
    return st


def _run_on_ue(fn_gen, coalesce_key=None):
    """Queue a generator/callable to execute on Unreal's Slate main thread and wait for result."""
    global LAST_ACTIVITY_TIME
    LAST_ACTIVITY_TIME = time.time()
    done = threading.Event()
    box = {'ok': False, 'data': None, 'error': None, 'exc': None}
    JOB_QUEUE.put(fn_gen, done, box, coalesce_key=coalesce_key, superseded_data_fn=_superseded_state)
    done.wait(timeout=90.0)
    if not done.is_set():
        raise TimeoutError('Unreal engine action timed out')
    if not box['ok']:
        if isinstance(box.get('exc'), (PayloadTooLargeError, ValueError)):
            raise box['exc']
        raise RuntimeError(box['error'])
    return box['data']


def _slate_tick(_delta):
    global BOOT_TICKS, ACTIVE_GEN, ACTIVE_RES, LAST_ACTIVITY_TIME, LAST_CLIENT_SEEN, _IN_SLATE_TICK
    if SHUTTING_DOWN or _IN_SLATE_TICK:
        return
    _IN_SLATE_TICK = True
    try:
        if not ENGINE.ready:
            BOOT_TICKS += 1
            ENGINE._set_progress(ENGINE.boot_stage, min(28, 10 + BOOT_TICKS * 3))
            if BOOT_TICKS == 6:
                try:
                    ENGINE.init_stage()
                except Exception as exc:
                    ENGINE._set_progress('Studio could not finish starting. Please close and reopen Canvas Face Studio.', ENGINE.boot_progress)
                    _log(traceback.format_exc())
            return

        now = time.time()

        # Auto-exit watchdog if the UI window closed (2.5s reload grace) or heartbeat stopped (600s / 10 min idle)
        if ACTIVE_GEN is None and JOB_QUEUE.empty() and HAS_CLIENT:
            if WINDOW_CLOSED_AT is not None and (now - WINDOW_CLOSED_AT) >= 2.5:
                _log('App window closed; shutting down Unreal Engine cleanly.')
                _trigger_ue_exit()
                return
            if LAST_CLIENT_SEEN > 0.0 and (now - LAST_CLIENT_SEEN) >= 600.0:
                _log('No UI heartbeat for 600s; shutting down Unreal Engine cleanly.')
                _trigger_ue_exit()
                return

        if ACTIVE_GEN is None:
            item = JOB_QUEUE.get_nowait()
            if item is not None:
                _ckey, fn_gen, done, box = item
                LAST_ACTIVITY_TIME = now
                LAST_CLIENT_SEEN = now
                ENGINE._set_max_fps(60)
                ACTIVE_RES = (done, box)
                try:
                    res = fn_gen()
                    if hasattr(res, '__next__'):
                        ACTIVE_GEN = res
                    else:
                        box['ok'] = True
                        box['data'] = res
                        done.set()
                        ACTIVE_RES = None
                        LAST_CLIENT_SEEN = time.time()
                except (ValueError, PayloadTooLargeError) as exc:
                    _log(f'Validation rejected: {exc}')
                    box['exc'] = exc
                    box['error'] = str(exc)
                    done.set()
                    ACTIVE_RES = None
                    ACTIVE_GEN = None
                    LAST_CLIENT_SEEN = time.time()
                except Exception as exc:
                    _log(traceback.format_exc())
                    box['exc'] = exc
                    box['error'] = str(exc)
                    done.set()
                    ACTIVE_RES = None
                    ACTIVE_GEN = None
                    LAST_CLIENT_SEEN = time.time()
                    return
            elif ENGINE.ch and ENGINE.actor and ENGINE._refine_times and now >= ENGINE._refine_times[0]:
                ENGINE._refine_times.pop(0)
                LAST_ACTIVITY_TIME = now
                ENGINE._set_max_fps(60)
                ENGINE._post_assembly_sync(force_groom_dirty=False, sync_seam=False)
                ACTIVE_RES = (threading.Event(), {'ok': False, 'data': None, 'error': None, 'exc': None})
                ACTIVE_GEN = ENGINE.capture_frame_now(warmup_ticks=3, settle_sec=0.0, draft=False, reinit_grooms=True)
            else:
                # Idle power diet: drop to 2 FPS after 4 seconds idle -> near 0% laptop GPU/CPU!
                if (now - LAST_ACTIVITY_TIME) >= 4.0:
                    ENGINE._set_max_fps(2)
                return

        if ACTIVE_GEN is not None:
            LAST_ACTIVITY_TIME = now
            ENGINE._set_max_fps(60)
            done, box = ACTIVE_RES
            try:
                next(ACTIVE_GEN)
            except StopIteration as stop:
                box['ok'] = True
                box['data'] = stop.value
                done.set()
                ACTIVE_GEN = None
                ACTIVE_RES = None
                LAST_CLIENT_SEEN = time.time()
            except Exception as exc:
                _log(traceback.format_exc())
                box['exc'] = exc
                box['error'] = str(exc)
                done.set()
                ACTIVE_GEN = None
                ACTIVE_RES = None
                LAST_CLIENT_SEEN = time.time()
    finally:
        _IN_SLATE_TICK = False


class StudioHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, fmt, *args):
        pass

    def _has_valid_token(self):
        if not SESSION_TOKEN:
            return True
        hdr_tok = (self.headers.get('X-CFS-Token') or '').strip()
        if hdr_tok and hmac.compare_digest(hdr_tok, SESSION_TOKEN):
            return True
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        q_tok = (qs.get('token', [''])[0] or '').strip()
        if q_tok and hmac.compare_digest(q_tok, SESSION_TOKEN):
            return True
        return False

    def _cors_origin_for_request(self, is_preflight=False):
        origin = (self.headers.get('Origin') or '').strip()
        if not origin:
            return None
        port = self.server.server_port
        if origin in (f'http://127.0.0.1:{port}', f'http://localhost:{port}'):
            return origin
        if origin == 'null':
            if is_preflight:
                # Allow file:// boot.html CORS preflight for X-CFS-Token when session token auth is active
                req_hdrs = (self.headers.get('Access-Control-Request-Headers') or '').lower()
                if SESSION_TOKEN and ('x-cfs-token' in req_hdrs or self._has_valid_token()):
                    return 'null'
                return None
            if SESSION_TOKEN and self._has_valid_token():
                return 'null'
            return None
        return None

    def _check_auth(self):
        if self._has_valid_token():
            return True
        self._send_json({'ok': False, 'error': 'Unauthorized'}, 403)
        return False

    def _drain_small_body(self, limit=8192):
        try:
            n = int((self.headers.get('Content-Length') or '0').strip())
            if 0 < n <= limit:
                self.rfile.read(n)
        except Exception:
            pass

    def _send_json(self, obj, code=200):
        raw = json.dumps(obj).encode('utf-8')
        if code >= 400:
            self.close_connection = True
        self.send_response(code)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(raw)))
        self.send_header('Cache-Control', 'no-store')
        if code >= 400:
            self.send_header('Connection', 'close')
        cors_origin = self._cors_origin_for_request()
        if cors_origin:
            self.send_header('Access-Control-Allow-Origin', cors_origin)
            self.send_header('Vary', 'Origin')
        self.end_headers()
        self.wfile.write(raw)
        self.wfile.flush()

    def _send_bytes(self, raw, mime, code=200, cache_hdr='no-store'):
        if code >= 400:
            self.close_connection = True
        payload = b'' if code == 204 else raw
        self.send_response(code)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(len(payload)))
        self.send_header('Cache-Control', cache_hdr)
        if code >= 400:
            self.send_header('Connection', 'close')
        cors_origin = self._cors_origin_for_request()
        if cors_origin:
            self.send_header('Access-Control-Allow-Origin', cors_origin)
            self.send_header('Vary', 'Origin')
        self.end_headers()
        if payload:
            self.wfile.write(payload)
        self.wfile.flush()

    def _parse_content_length(self, max_bytes):
        raw_cl = (self.headers.get('Content-Length') or '0').strip()
        try:
            n = int(raw_cl)
        except ValueError as exc:
            raise ValueError('Invalid Content-Length header') from exc
        if n < 0:
            raise ValueError('Negative Content-Length header')
        if n > max_bytes:
            raise PayloadTooLargeError(f'Payload exceeds {max_bytes} byte limit')
        return n

    def _read_json(self):
        n = self._parse_content_length(MAX_JSON_BYTES)
        if n <= 0:
            return {}
        try:
            return json.loads(self.rfile.read(n).decode('utf-8'))
        except Exception as exc:
            _log(f'Invalid JSON request body: {exc}')
            raise ValueError('Could not read that request — please try again.') from exc

    def do_OPTIONS(self):
        origin = (self.headers.get('Origin') or '').strip()
        cors_origin = self._cors_origin_for_request(is_preflight=True)
        if origin and not cors_origin:
            self.close_connection = True
            self.send_response(403)
            self.send_header('Content-Length', '0')
            self.send_header('Connection', 'close')
            self.end_headers()
            return
        self.send_response(204)
        self.send_header('Content-Length', '0')
        if cors_origin:
            self.send_header('Access-Control-Allow-Origin', cors_origin)
            self.send_header('Vary', 'Origin')
        self.send_header('Access-Control-Allow-Methods', 'GET, POST, OPTIONS')
        self.send_header('Access-Control-Allow-Headers', 'Content-Type, X-CFS-Token')
        self.end_headers()

    def do_GET(self):
        global HAS_CLIENT, LAST_CLIENT_SEEN, WINDOW_CLOSED_AT
        parsed = urllib.parse.urlparse(self.path)
        path = urllib.parse.unquote(parsed.path)

        if path in ('/', '/index.html'):
            HAS_CLIENT = True
            LAST_CLIENT_SEEN = time.time()
            WINDOW_CLOSED_AT = None
            fp = os.path.join(UI_DIR, 'index.html')
            if os.path.exists(fp):
                self._send_bytes(open(fp, 'rb').read(), 'text/html; charset=utf-8')
            else:
                self._send_bytes(b'<h1>UI missing</h1>', 'text/html', 404)
            return

        if path.startswith('/thumbs/grooms/'):
            rel = path[len('/thumbs/grooms/'):].strip('/')
            parts = [p for p in rel.split('/') if p and p not in ('.', '..')]
            if len(parts) == 2:
                slot_clean = re.sub(r'[^A-Za-z0-9_-]+', '', parts[0])
                fn_clean = os.path.basename(parts[1])
                fp = os.path.join(GROOM_THUMBS_DIR, slot_clean, fn_clean)
                if os.path.exists(fp):
                    self._send_bytes(open(fp, 'rb').read(), 'image/jpeg', cache_hdr='public, max-age=86400')
                    return
            self._send_bytes(b'', 'image/jpeg', 404)
            return

        if path.startswith('/thumbs/'):
            fn = os.path.basename(path)
            fp = os.path.join(THUMBS_DIR, fn)
            if os.path.exists(fp):
                self._send_bytes(open(fp, 'rb').read(), 'image/jpeg', cache_hdr='public, max-age=86400')
            else:
                self._send_bytes(b'', 'image/jpeg', 404)
            return

        if path.startswith('/char_preview/'):
            cname = _safe_name(os.path.basename(path).replace('.png', '').replace('.jpg', ''))
            fp_png = os.path.join(CHARS_FS, cname, 'preview.png')
            fp_jpg = os.path.join(CHARS_FS, cname, 'preview.jpg')
            if os.path.exists(fp_png):
                raw_p = open(fp_png, 'rb').read()
                mime_p = 'image/jpeg' if raw_p.startswith(b'\xff\xd8') else 'image/png'
                self._send_bytes(raw_p, mime_p)
            elif os.path.exists(fp_jpg):
                self._send_bytes(open(fp_jpg, 'rb').read(), 'image/jpeg')
            else:
                self._send_bytes(b'', 'image/png', 404)
            return

        if path.startswith('/api/'):
            if not self._check_auth():
                return
            HAS_CLIENT = True
            LAST_CLIENT_SEEN = time.time()
            WINDOW_CLOSED_AT = None

        if path == '/api/status':
            self._send_json({
                'ready': ENGINE.ready,
                'stage': ENGINE.boot_stage,
                'progress': ENGINE.boot_progress,
                'loading_stage': ENGINE.loading_stage,
                'loading_pct': ENGINE.loading_pct,
                'character': ENGINE.char_name,
                'frame_seq': ENGINE.frame_seq,
                'hq_seq': ENGINE.hq_seq,
                'quality': ENGINE.quality,
                'graphics_settings': dict(ENGINE.graphics_settings),
                'photo_mode': ENGINE.photo_mode,
                'styling_hair': ENGINE.styling_hair,
                'emote': ENGINE.current_emote,
                'can_undo': len(ENGINE.undo_stack) > 0,
                'can_redo': len(ENGINE.redo_stack) > 0,
            })
            return

        if path == '/api/settings/graphics':
            self._send_json({'ok': True, 'graphics_settings': dict(ENGINE.graphics_settings)})
            return

        if path == '/api/photo/state':
            self._send_json({'ok': True, 'photo': ENGINE.read_photo_state(), 'graphics_settings': dict(ENGINE.graphics_settings)})
            return

        if path == '/api/photo/list':
            self._send_json({'ok': True, 'photos': ENGINE.list_saved_photos()})
            return

        if path.startswith('/api/photo/file/'):
            raw_fn = path[len('/api/photo/file/'):]
            if (
                not raw_fn
                or '/' in raw_fn
                or '\\' in raw_fn
                or '..' in raw_fn
                or '\x00' in raw_fn
                or os.path.basename(raw_fn) != raw_fn
                or not re.fullmatch(r'[A-Za-z0-9._-]+\.png', raw_fn, re.IGNORECASE)
            ):
                self._send_json({'ok': False, 'error': 'Invalid photo filename'}, 400)
                return
            photos_root = os.path.realpath(PHOTOS_DIR)
            real_fp = os.path.realpath(os.path.join(photos_root, raw_fn))
            if not real_fp.startswith(photos_root + os.sep):
                self._send_json({'ok': False, 'error': 'Invalid photo path'}, 400)
                return
            if not os.path.isfile(real_fp):
                self._send_json({'ok': False, 'error': 'Photo not found'}, 404)
                return
            self._send_bytes(open(real_fp, 'rb').read(), 'image/png', cache_hdr='private, max-age=3600')
            return

        if path.startswith('/api/character/overlay_image/'):
            if not ENGINE.char_name:
                self._send_json({'ok': False, 'error': 'No active character'}, 404)
                return
            raw_oid = path[len('/api/character/overlay_image/'):].strip()
            if raw_oid.lower().endswith('.png'):
                raw_oid = raw_oid[:-4]
            if not raw_oid or '/' in raw_oid or '\\' in raw_oid or '..' in raw_oid or '\x00' in raw_oid:
                self._send_json({'ok': False, 'error': 'Invalid overlay id'}, 400)
                return
            oid = _safe_name(raw_oid)
            chars_root = os.path.realpath(CHARS_FS)
            real_fp = os.path.realpath(os.path.join(chars_root, ENGINE.char_name, f'overlay_{oid}.png'))
            if not real_fp.startswith(chars_root + os.sep):
                self._send_json({'ok': False, 'error': 'Invalid overlay path'}, 400)
                return
            if not os.path.isfile(real_fp):
                self._send_json({'ok': False, 'error': 'Overlay image not found'}, 404)
                return
            self._send_bytes(open(real_fp, 'rb').read(), 'image/png', cache_hdr='no-store')
            return

        if path == '/api/frame':
            if ENGINE.latest_png:
                self._send_bytes(ENGINE.latest_png, ENGINE.latest_mime, cache_hdr='private, max-age=60')
            else:
                self._send_bytes(b'', ENGINE.latest_mime, 204)
            return

        if path == '/api/frame_starter':
            if ENGINE.starter_png:
                self._send_bytes(ENGINE.starter_png, ENGINE.starter_mime, cache_hdr='private, max-age=60')
            else:
                self._send_bytes(b'', ENGINE.starter_mime, 204)
            return

        if path == '/api/catalog':
            self._send_json({
                'creator': ENGINE.get_creator(),
                'version': APP_VERSION,
                'quality': ENGINE.quality,
                'graphics_settings': dict(ENGINE.graphics_settings),
                'graphics_presets': list(GRAPHICS_PRESETS.keys()),
                'presets': [{'name': n, 'gender': g, 'thumb': f'/thumbs/{n}.jpg?v=4'} for n, g in PRESET_META],
                'saved': ENGINE.list_saved_characters(),
                'grooms': ENGINE.grooms_catalog or {},
                'body_presets': BODY_PRESET_META,
                'outfit_style_presets': OUTFIT_STYLE_PRESETS,
                'archetypes': ARCHETYPE_META,
                'emotes': EMOTE_CATALOG,
                'photo_backdrops': PHOTO_BACKDROPS_META,
                'photo_poses': PHOTO_POSES_META,
                'photo_filters': PHOTO_FILTERS_META,
                'photo_lighting_presets': PHOTO_LIGHTING_META,
                'photo_aspects': list(PHOTO_ASPECT_RATIOS.keys()),
                'photo_resolutions': list(PHOTO_RESOLUTIONS.keys()),
                'enums': {
                    'freckles_mask': ['None', 'Type1', 'Type2', 'Type3'],
                    'iris_pattern': [f'Iris00{i}' for i in range(1, 10)],
                    'eye_makeup': [
                        'None', 'ThinLiner', 'SoftSmokey', 'FullThinLiner', 'CatEye',
                        'PandaSmudge', 'DramaticSmudge', 'DoubleMod', 'ClassicBar',
                    ],
                    'blush': ['None', 'Angled', 'Apple', 'LowSweep', 'HighCurve'],
                    'lips': ['None', 'Natural', 'Hollywood', 'Cupid'],
                },
            })
            return

        if path == '/api/state':
            try:
                data = _run_on_ue(lambda: ENGINE.read_state())
                self._send_json(data)
            except Exception as exc:
                self._send_json({'error': str(exc)}, 500)
            return

        self._send_json({'error': 'Not found'}, 404)

    def do_POST(self):
        global HAS_CLIENT, LAST_CLIENT_SEEN, WINDOW_CLOSED_AT
        path = urllib.parse.urlparse(self.path).path
        try:
            origin = (self.headers.get('Origin') or '').strip()
            if origin and self._cors_origin_for_request() is None:
                self._drain_small_body()
                self._send_json({'ok': False, 'error': 'Forbidden origin'}, 403)
                return

            if path.startswith('/api/') and not self._has_valid_token():
                self._drain_small_body()
                self._send_json({'ok': False, 'error': 'Unauthorized'}, 403)
                return

            if path == '/api/window_closed':
                n = self._parse_content_length(MAX_JSON_BYTES)
                if n > 0:
                    self.rfile.read(n)
                HAS_CLIENT = True
                WINDOW_CLOSED_AT = time.time()
                self._send_json({'ok': True})
                return

            HAS_CLIENT = True
            LAST_CLIENT_SEEN = time.time()
            WINDOW_CLOSED_AT = None

            if path in ('/api/character/import_zip', '/api/import_zip'):
                n = self._parse_content_length(MAX_UPLOAD_BYTES)
                raw = self.rfile.read(n) if n > 0 else b''
                res = _run_on_ue(lambda: ENGINE.import_zip_bytes(raw))
                self._send_json(res)
                return

            body = self._read_json()

            if path == '/api/profile':
                self._send_json(ENGINE.set_creator(body.get('creator', '')))
                return

            if path == '/api/quality':
                def job():
                    yield from ENGINE.apply_quality_gen(body.get('quality', 'balanced'))
                    return ENGINE.read_state()
                self._send_json(_run_on_ue(job))
                return

            if path == '/api/settings/graphics':
                def job():
                    yield from ENGINE.apply_graphics_settings_gen(body)
                    return ENGINE.read_state()
                self._send_json(_run_on_ue(job))
                return

            if path == '/api/photo/enter':
                def job():
                    yield from ENGINE.enter_photo_mode_gen(body)
                    return ENGINE.read_state()
                self._send_json(_run_on_ue(job))
                return

            if path == '/api/photo/exit':
                def job():
                    yield from ENGINE.exit_photo_mode_gen()
                    return ENGINE.read_state()
                self._send_json(_run_on_ue(job))
                return

            if path == '/api/photo/camera':
                draft = bool(body.get('draft', False))

                def job():
                    yield from ENGINE.photo_camera_gen(body)
                    return ENGINE.read_slim_draft_state() if draft else ENGINE.read_state()

                self._send_json(_run_on_ue(job, coalesce_key='draft:photo_camera' if draft else None))
                return

            if path == '/api/photo/backdrop':
                draft = bool(body.get('draft', False))

                def job():
                    yield from ENGINE.photo_backdrop_gen(body)
                    return ENGINE.read_slim_draft_state() if draft else ENGINE.read_state()

                self._send_json(_run_on_ue(job, coalesce_key='draft:photo_backdrop' if draft else None))
                return

            if path in ('/api/photo/filter', '/api/photo/filters'):
                draft = bool(body.get('draft', False))

                def job():
                    yield from ENGINE.photo_filter_gen(body)
                    return ENGINE.read_slim_draft_state() if draft else ENGINE.read_state()

                self._send_json(_run_on_ue(job, coalesce_key='draft:photo_filter' if draft else None))
                return

            if path in ('/api/photo/lighting', '/api/photo/lights'):
                draft = bool(body.get('draft', False))

                def job():
                    yield from ENGINE.photo_lighting_gen(body)
                    return ENGINE.read_slim_draft_state() if draft else ENGINE.read_state()

                self._send_json(_run_on_ue(job, coalesce_key='draft:photo_lighting' if draft else None))
                return

            if path == '/api/photo/cast/add':
                def job():
                    yield from ENGINE.photo_cast_add_gen(body)
                    return ENGINE.read_state()
                self._send_json(_run_on_ue(job))
                return

            if path == '/api/photo/cast/update':
                draft = bool(body.get('draft', False))
                cid = str(body.get('id') or body.get('cast_id') or 'main')

                def job():
                    yield from ENGINE.photo_cast_update_gen(body)
                    return ENGINE.read_slim_draft_state() if draft else ENGINE.read_state()

                self._send_json(_run_on_ue(job, coalesce_key=f'draft:photo_cast:{cid}' if draft else None))
                return

            if path == '/api/photo/cast/remove':
                def job():
                    yield from ENGINE.photo_cast_remove_gen(body)
                    return ENGINE.read_state()
                self._send_json(_run_on_ue(job))
                return

            if path == '/api/photo/capture':
                def job():
                    res = yield from ENGINE.photo_capture_gen(body)
                    return res
                self._send_json(_run_on_ue(job))
                return

            if path == '/api/photo/delete':
                self._send_json(ENGINE.delete_saved_photo(body.get('filename', '')))
                return

            if path == '/api/photo/open_folder':
                self._send_json(ENGINE.open_photos_folder())
                return

            if path in ('/api/open_exports_folder', '/api/character/open_exports_folder'):
                self._send_json(ENGINE.open_exports_folder())
                return

            if path == '/api/render_hq':
                def job():
                    ENGINE._drag_undo_key = None
                    if ENGINE.ch and ENGINE.actor:
                        yield from ENGINE.capture_frame_now(warmup_ticks=3, draft=False)
                    return ENGINE.read_state()
                self._send_json(_run_on_ue(job, coalesce_key='render_hq'))
                return

            if path == '/api/camera':
                draft = bool(body.get('draft', False))

                def job():
                    old_light = ENGINE.cam['lighting']
                    if 'yaw' in body and body['yaw'] is not None:
                        ENGINE.cam['yaw'] = round(_normalize_yaw(body['yaw']), 2)
                    if 'pitch' in body and body['pitch'] is not None:
                        ENGINE.cam['pitch'] = round(_clamp(body['pitch'], -50.0, 50.0), 2)
                    if 'dist' in body and body['dist'] is not None:
                        ENGINE.cam['dist'] = round(_clamp(body['dist'], 35.0, 260.0), 2)
                    if 'target_z' in body and body['target_z'] is not None:
                        ENGINE.cam['target_z'] = round(_clamp(body['target_z'], -95.0, 30.0), 2)
                    if 'lens_mm' in body and body['lens_mm'] is not None:
                        ENGINE.cam['lens_mm'] = round(_clamp(body['lens_mm'], 18.0, 150.0), 2)
                    if 'lighting' in body and body['lighting'] is not None:
                        ENGINE.cam['lighting'] = body['lighting']
                    if ENGINE.cam['lighting'] != old_light:
                        ENGINE._setup_lights(ENGINE.cam['lighting'])
                    yield from ENGINE.capture_frame_now(warmup_ticks=1 if draft else 3, draft=draft)
                    return ENGINE.read_slim_draft_state() if draft else ENGINE.read_state()

                self._send_json(_run_on_ue(job, coalesce_key='draft:camera' if draft else None))
                return

            if path == '/api/lights':
                draft = bool(body.get('draft', False))

                def job():
                    yield from ENGINE.apply_lights_gen(body)
                    return ENGINE.read_slim_draft_state() if draft else ENGINE.read_state()

                self._send_json(_run_on_ue(job, coalesce_key='draft:lights' if draft else None))
                return

            if path == '/api/emote':
                draft = bool(body.get('draft', body.get('emote') == 'talk'))

                def job():
                    yield from ENGINE.apply_emote_gen(body)
                    return ENGINE.read_slim_draft_state() if draft else ENGINE.read_state()

                self._send_json(_run_on_ue(job, coalesce_key='draft:emote' if draft else None))
                return

            if path == '/api/character/create':
                def job():
                    yield from ENGINE.create_character_gen(body.get('name', 'Character01'), body.get('preset', 'Vivian'))
                    return ENGINE.read_state()
                self._send_json(_run_on_ue(job))
                return

            if path == '/api/character/open':
                def job():
                    yield from ENGINE.open_character_gen(body['asset_path'], body['name'])
                    return ENGINE.read_state()
                self._send_json(_run_on_ue(job))
                return

            if path == '/api/character/rename':
                def job():
                    res = yield from ENGINE.rename_character_gen(body['new_name'], body.get('old_name'))
                    return res
                self._send_json(_run_on_ue(job))
                return

            if path == '/api/character/duplicate':
                self._send_json(_run_on_ue(lambda: ENGINE.duplicate_character(body['name'], body.get('new_name'))))
                return

            if path == '/api/character/delete':
                self._send_json(_run_on_ue(lambda: ENGINE.delete_character(body['name'])))
                return

            if path in ('/api/open_library_folder', '/api/character/open_folder'):
                self._send_json(ENGINE.open_library_folder())
                return

            if path == '/api/character/blend':
                draft = bool(body.get('draft', False))

                def job():
                    yield from ENGINE.apply_blend_gen(body.get('weights', {}), draft=draft)
                    return ENGINE.read_slim_draft_state() if draft else ENGINE.read_state()

                self._send_json(_run_on_ue(job, coalesce_key='draft:blend' if draft else None))
                return

            if path == '/api/character/sculpt':
                draft = bool(body.get('draft', False))
                ckey = None
                if draft:
                    if body.get('mode') == 'point':
                        ckey = None  # Keep sequential point-drag deltas intact
                    else:
                        ckey = f"draft:sculpt:{body.get('region', '')}.{body.get('control', '')}:{body.get('symmetry', 'both')}"

                def job():
                    yield from ENGINE.apply_sculpt_gen(body)
                    return ENGINE.read_slim_draft_state() if draft else ENGINE.read_state()

                self._send_json(_run_on_ue(job, coalesce_key=ckey))
                return

            if path == '/api/character/skin':
                draft = bool(body.get('draft', False))

                def job():
                    yield from ENGINE.apply_skin_gen(body)
                    return ENGINE.read_slim_draft_state() if draft else ENGINE.read_state()

                self._send_json(_run_on_ue(job, coalesce_key='draft:skin' if draft else None))
                return

            if path == '/api/character/eyes':
                draft = bool(body.get('draft', False))

                def job():
                    yield from ENGINE.apply_eyes_gen(body)
                    return ENGINE.read_slim_draft_state() if draft else ENGINE.read_state()

                self._send_json(_run_on_ue(job, coalesce_key='draft:eyes' if draft else None))
                return

            if path == '/api/character/makeup':
                draft = bool(body.get('draft', False))

                def job():
                    yield from ENGINE.apply_makeup_gen(body)
                    return ENGINE.read_slim_draft_state() if draft else ENGINE.read_state()

                self._send_json(_run_on_ue(job, coalesce_key='draft:makeup' if draft else None))
                return

            if path == '/api/character/teeth':
                draft = bool(body.get('draft', False))

                def job():
                    yield from ENGINE.apply_teeth_gen(body)
                    return ENGINE.read_slim_draft_state() if draft else ENGINE.read_state()

                self._send_json(_run_on_ue(job, coalesce_key='draft:teeth' if draft else None))
                return

            if path == '/api/character/grooms':
                draft = bool(body.get('draft', False)) and not bool(body.get('slots'))

                def job():
                    yield from ENGINE.apply_grooms_gen(body)
                    return ENGINE.read_slim_draft_state() if draft else ENGINE.read_state()

                self._send_json(_run_on_ue(job, coalesce_key='draft:grooms' if draft else None))
                return

            if path == '/api/character/body':
                draft = bool(body.get('draft', False))

                def job():
                    yield from ENGINE.apply_body_gen(body)
                    return ENGINE.read_slim_draft_state() if draft else ENGINE.read_state()

                self._send_json(_run_on_ue(job, coalesce_key='draft:body' if draft else None))
                return

            if path == '/api/character/body_preset':
                def job():
                    yield from ENGINE.apply_body_preset_gen(body.get('preset', 'fit'))
                    return ENGINE.read_state()
                self._send_json(_run_on_ue(job))
                return

            if path == '/api/character/outfit':
                def job():
                    yield from ENGINE.apply_outfit_gen(body)
                    return ENGINE.read_state()
                self._send_json(_run_on_ue(job))
                return

            if path == '/api/character/outfit_style':
                draft = bool(body.get('draft', False))

                def job():
                    yield from ENGINE.apply_outfit_style_gen(body)
                    return ENGINE.read_slim_draft_state() if draft else ENGINE.read_state()

                self._send_json(_run_on_ue(job, coalesce_key='draft:outfit_style' if draft else None))
                return

            if path == '/api/character/archetype':
                def job():
                    yield from ENGINE.apply_archetype_gen(body)
                    return ENGINE.read_state()
                self._send_json(_run_on_ue(job))
                return

            if path == '/api/character/overlays':
                draft = bool(body.get('draft', False))

                def job():
                    yield from ENGINE.apply_overlays_gen(body)
                    return ENGINE.read_slim_draft_state() if draft else ENGINE.read_state()

                self._send_json(_run_on_ue(job, coalesce_key='draft:overlays' if draft else None))
                return

            if path == '/api/character/undo':
                def job():
                    yield from ENGINE.undo_gen()
                    return ENGINE.read_state()
                self._send_json(_run_on_ue(job))
                return

            if path == '/api/character/redo':
                def job():
                    yield from ENGINE.redo_gen()
                    return ENGINE.read_state()
                self._send_json(_run_on_ue(job))
                return

            if path == '/api/character/reset':
                def job():
                    yield from ENGINE.reset_scope_gen(body.get('scope', 'all'))
                    return ENGINE.read_state()
                self._send_json(_run_on_ue(job))
                return

            if path == '/api/character/randomize':
                def job():
                    yield from ENGINE.randomize_scope_gen(
                        body.get('scope', 'all'),
                        body.get('mode', 'human'),
                        keep_gender=body.get('keep_gender', True),
                        include_makeup=body.get('include_makeup', None),
                    )
                    return ENGINE.read_state()
                self._send_json(_run_on_ue(job))
                return

            if path == '/api/character/export_code':
                self._send_json(_run_on_ue(lambda: ENGINE.export_share_code()))
                return

            if path == '/api/character/import_code':
                def job():
                    yield from ENGINE.import_share_code_gen(body.get('code', ''), body.get('name'))
                    return ENGINE.read_state()
                self._send_json(_run_on_ue(job))
                return

            if path == '/api/character/save':
                def job():
                    want_name = body.get('name')
                    if want_name and ENGINE.char_name and _safe_name(want_name) != ENGINE.char_name:
                        yield from ENGINE.rename_character_gen(want_name)
                    return ENGINE.save_current()
                self._send_json(_run_on_ue(job))
                return

            if path == '/api/character/export_zip':
                res = _run_on_ue(lambda: ENGINE.export_zip(body.get('name'), body.get('notes', ''), body.get('creator')))
                self._send_json(res)
                return

            if path == '/api/open_native_ue':
                def job():
                    if ENGINE.ch:
                        ENGINE.save_current()
                        ap = ENGINE.char_path
                    else:
                        ap = ''
                    trig = os.path.join(TMP_DIR, 'switch_native.json')
                    with open(trig, 'w', encoding='utf-8') as fh:
                        json.dump({'asset_path': ap, 'name': ENGINE.char_name or ''}, fh)
                    _trigger_ue_exit()
                    return {'switching': True, 'asset_path': ap}
                self._send_json(_run_on_ue(job))
                return

            if path == '/api/shutdown':
                def job():
                    _trigger_ue_exit()
                    return {'ok': True}
                self._send_json(_run_on_ue(job))
                return

            self._send_json({'error': 'Unknown endpoint'}, 404)
        except PayloadTooLargeError as exc:
            self._send_json({'ok': False, 'error': str(exc)}, 413)
        except ValueError as exc:
            self._send_json({'ok': False, 'error': str(exc)}, 400)
        except Exception as exc:
            _log(traceback.format_exc())
            msg = str(exc).strip()
            safe_msg = msg if (msg and len(msg) < 160 and not any(tok in msg for tok in ('Traceback', '0x', '.uasset', '/Game/', 'KeyError', 'AttributeError', 'TypeError'))) else 'Something went wrong on that step. Please try again.'
            self._send_json({'ok': False, 'error': safe_msg}, 500)


def start():
    global TICK_HANDLE, SERVER
    port = int(os.environ.get('MHFS_PORT', '18492'))
    SERVER = StudioHTTPServer(('127.0.0.1', port), Handler)
    t = threading.Thread(target=SERVER.serve_forever, daemon=True)
    t.start()
    TICK_HANDLE = unreal.register_slate_post_tick_callback(_slate_tick)
    _log(f'Canvas Face Studio v{APP_VERSION} HTTP bridge listening on http://127.0.0.1:{port}')
