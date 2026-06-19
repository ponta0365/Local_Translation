# Third-Party Notices

This project is distributed under the GNU General Public License v3.0 or later.
The application depends on, bundles, or interacts with the following third-party
projects and runtimes. Keep their upstream license terms when redistributing.

## Runtime dependencies

- `PySide6` - LGPLv3 / GPLv3, Qt for Python
- `PyAudioWPatch` - MIT
- `NumPy` - BSD 3-Clause
- `requests` - Apache License 2.0
- `jsonschema` - MIT
- `whisper.cpp` - MIT
- `Ollama` - MIT

## Packaging/runtime artifacts

- Python runtime and standard library components from the selected Python
  distribution
- PyInstaller build output, if you distribute the generated EXE
- Windows runtime DLLs and Qt DLLs copied by PyInstaller or shipped by the
  Python/Qt distributions

## Notes

- The application does not bundle Whisper models by default. Users download
  model files separately through the setup flow or by manual placement.
- If you add new bundled assets, confirm their upstream licenses before release.
