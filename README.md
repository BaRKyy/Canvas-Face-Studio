# Canvas Face Studio

A free Windows desktop character creator and photo booth powered by Unreal Engine 5.9 MetaHuman in the background. You don't need to know Unreal Engine to use it. Double-click the launcher, pick a starter face, sculpt humans or fantasy characters, take studio photos, and share them in Discord with a small `.zip` or a short Face Code.

## What it is

Unreal's MetaHuman Creator makes great 3D characters, but opening the full engine editor just to tweak a face or take a few portraits can feel like a lot of overhead. Canvas Face Studio hides the Unreal editor in the background and gives you a straightforward desktop window instead:

- 29 starter faces you can edit directly or blend together (up to 3 at once)
- Simple controls for everyday faces, plus Advanced sliders and collapsible `More Options` for pointed ears, fangs, two different eye colors, fantasy skin colors, and custom painted 3D scars/tattoos
- 94 hair, eyebrow, eyelash, beard, and mustache styles, plus 12 body presets and outfit color swatches
- `Quick Archetypes` (`High Elf`, `Dark Elf`, `Vampire`, `Orc`, `Demon`, `Cyber`, `Undead`, `Alien`, `Elder`) if you want a fast starting point
- Built-in `Photo Mode` for solo portraits, 4-character group shots, green screens, and transparent PNG cutouts
- Runs 100% locally on your own PC with no account or cloud uploads

## Screenshots

| Character Studio | Photo Mode | Green Screen / Cutout |
| :---: | :---: | :---: |
| ![Character Studio](docs/screenshots/studio.png) | ![Photo Mode](docs/screenshots/photo_mode.png) | ![Green Screen](docs/screenshots/greenscreen.png) |

## What you need

- Windows 10 or Windows 11 (64-bit)
- 8-12 GB RAM minimum (16 GB recommended)
- DirectX 11 or 12 graphics card (4-6 GB laptops are fine in `Laptop / Light` mode)
- Free **Unreal Engine 5.9** installed via Epic Games Launcher with **MetaHuman Creator Core Data** checked

## How to install

1. Download the latest release `.zip` from [Releases](https://github.com/BaRKyy/Canvas-Face-Studio/releases) and extract it anywhere on your PC.
2. Double-click `Open Face Studio.bat`.
3. If Unreal Engine 5.9 isn't installed yet, the Setup window opens automatically:
   - Don't have Epic Games Launcher? Click `Install Epic Games Launcher (Auto-Download)` to pull and run Epic's official installer.
   - Click `Open Epic Games Launcher (Unreal Library)`, click `+` next to Engine Versions, and pick **5.9**.
   - Before installing, open **Options** and check **MetaHuman Creator Core Data**. You can uncheck Android, iOS, Linux, and Debugging Symbols to save a lot of disk space.
   - Already have UE 5.9 on another drive? Click `Locate UnrealEditor.exe` and point to `UE_5.9\Engine\Binaries\Win64\UnrealEditor.exe`.
4. Once both checks turn green, click `Launch Canvas Face Studio`.

## Controls

In the editor:

- **Left-drag anywhere on the head or stage** to rotate 360° around your character and tilt up or down.
- **Left-click a face area** (with `Face Click` enabled) to jump straight to sculpting that region.
- **Right-drag** (or `Shift` + drag) to raise or lower camera height.
- **Mouse wheel** to zoom in and out.
- **Double-click the portrait** to reset back to `Front`.
- **Double-click any slider** to reset it to its default value.
- **Shortcuts:** `Ctrl+Z` undo, `Ctrl+Y` redo, `Ctrl+S` save, `Esc` close popups.

The bottom pill bar gives one-click camera angles (`Front`, `3/4 L`, `3/4 R`, `Side`, `Close-Up`, `Body`, `↺`). Switching tabs automatically frames what you're editing (close-up for Eyes/Makeup/Teeth, full body for Body); toggle `Lock View` if you'd rather keep your current angle.

A few handy tools right on the stage:

- `Ref Photo` lets you drop in any local PNG or JPG and view it either **Side-by-Side** or as a translucent **Ghost Overlay** over the 3D portrait (with transparency, zoom, position, and flip controls).
- `Hold Before` peeks back at the original starter face while you hold it down.
- The outfit button toggles between clothed and underwear views and lets you recolor the outfit (`Charcoal`, `White`, `Black`, `Navy`, `Crimson`, `Olive`, `Sand`, `Plum`, or a custom color).
- `Randomize` includes checkboxes for `Keep Current Gender / Build` and `Include Makeup`.

## Photo Mode

Click `Photo Mode` in the top bar whenever you want to pose characters and save high-res PNGs.

- **Camera:** Left-drag to orbit, right-drag (or `Shift` + drag) to pan, mouse wheel to zoom, and `W`/`A`/`S`/`D` + `Q`/`E` to fly freely around the stage. Click `Grid` to toggle a Rule of Thirds overlay, or adjust `Lens Zoom`, `Camera Tilt`, and `Background Blur` (with `Auto-Focus`).
- **Poses & Cast:** Put up to 4 characters in the same scene from `My Saved` or `Starter Faces`. Pick a quick group layout (`Duo Close`, `Side by Side`, `Back to Back`, `V-Squad`), move or rotate anyone individually, choose from 11 poses (with a timing slider to freeze any moment), and pick from 11 facial expressions.
- **Backdrops, Lighting & Filters:** Switch between studio colors, `Green Screen`, `Transparent PNG` (saves a transparent cutout PNG for thumbnails and overlays), or any custom color. Tune lighting presets and color filters on the right panel.
- **Saving & copying:** Click `Take Photo` to save a `1080p`, `1440p`, or `4K` PNG into your `Photos/` folder. Click `Open Photos` to open the folder, or click any photo in the bottom strip to `Copy Image` directly to your clipboard (ready to paste into Discord), download, or delete it.

## Performance & laptops

Canvas Face Studio dials down background rendering when you aren't moving anything so your GPU stays quiet while idle. On laptops or graphics cards with 6 GB graphics memory or less, it starts in `Laptop / Light` mode automatically.

Click the quality button in the top bar (next to the settings gear) to change presets at any time:

- `Laptop / Light`: easiest on laptops and integrated graphics
- `Balanced`: good default for most desktop GPUs
- `High Quality`: crisper shadows and higher preview sharpness
- `Max / Photo Studio`: turns on `Realistic Bounce Light` and `Real Reflections` (heavier, best for taking photos)

You can also flip individual options like `Full-Detail Hair Strands`, `Ultra-Sharp Shadows`, `Soft Contact Shadows`, `Soft Light Glow`, and `Smooth Edges`, or change your saved photo size (`1080p`, `1440p`, `4K`). Lowering graphics settings only affects your live preview and saved photos. Exported character files are always saved at full quality.

If you ever want to open your character inside the full Unreal Engine 5.9 editor, `Open in Unreal` is at the bottom of the Graphics Settings window.

## Sharing characters

Click `Share` in the top bar when you want to send a character to a friend or post it in Discord:

- **Discord .zip:** Click `Save .zip` to package the full Unreal character, preview image, Face Code, creator name, and any painted scars or tattoos into `Exports/` (kept under Discord's 10 MB limit). Hit `Open Exports Folder` right after to grab the file.
- **Character Sheet:** In the same tab, click `Create Character Sheet` to render a 4-angle turnaround card (Front, 3/4, Side, Full Body with your name and Face Code), then save it or hit `Copy Image` to paste straight into Discord.
- **Quick Face Code:** Switch to the `Quick Face Code` tab to copy a short `CFS1-...` text code. Anyone else can click `Paste Face Code` on the Library screen and use `Paste from Clipboard` to load the character live.
- **Importing:** Click `Import .zip` in the top bar to bring in someone else's exported `.zip`.

## Updates & your files

After the studio starts, the launcher checks GitHub in the background without holding up boot. If a newer verified release is found, you'll see an update prompt next time you launch (you can install it in one click or skip it). Updates verify the release security signature, back up files before copying, and only overwrite app files. Your personal files are left alone:

- `Content/Characters/`
- `Exports/`
- `Photos/`
- `graphics_settings.json`, `creator.json`, and `ue_path.txt`

## Troubleshooting

- **First launch takes around a minute:** Unreal Engine 5.9 builds its local graphics cache the first time you open the project. Launches after that are much quicker.
- **Unreal closed during startup:** If Unreal exits unexpectedly before the studio finishes loading, a dialog will pop up and offer to open `Saved/Logs/ue_bridge.log`. Usually this means `MetaHuman Creator Core Data` wasn't checked in Epic Games Launcher, another heavy 3D app took up GPU memory, or the graphics driver needs an update.
- **Choppy preview or loud laptop fans:** Open Graphics Settings in the top bar and switch to `Laptop / Light` (or turn off `Full-Detail Hair Strands` and `Realistic Bounce Light`).
- **Unreal Engine 5.9 is on another drive:** Use `Locate UnrealEditor.exe` in Setup, or write the full path to `UE_5.9\Engine\Binaries\Win64\UnrealEditor.exe` into `ue_path.txt`.
- **Offline use:** Once Unreal Engine 5.9 and MetaHuman Creator Core Data are installed, everything runs offline.
