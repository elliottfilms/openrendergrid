# Licence choice
Recommended and used: **Apache-2.0**.
- Code here depends only on the Python standard library; Qt (PySide6, LGPL) is *used from a Houdini installation the user already has*, not bundled.
- Houdini, Deadline, Nuke, Arnold etc. are proprietary and never redistributed; the project only calls tools users are authorised to run.
- Apache-2.0 is permissive, has an explicit patent grant, and does not force integrations with proprietary software to be copyleft. MIT is simpler but has no patent grant; GPLv3 would deter studio/university reuse and is awkward next to proprietary integrations.
- Open question for the owner: if the code was written as part of university coursework, check the university's IP policy before publishing. Do not publish until that is settled.
