# Qualified offline map data

These retained files let a guide resolve an observed giver position to the actual Retail map identifier without a game launch or a live database dependency. They do not establish a giver's coordinates or a zone's story era.

The CSV was acquired from `https://wago.tools/db2/UiMap/csv?build=12.1.5.70961` on 2026-11-19. Its SHA-256 is `c07589d908b00d7d079e9e88b8c50d80ae8bd36631a661615bd7e636e5bbb7b3`. The normalized JSON retains the build, source URL, acquisition time and pinned Blizzard UI constant revision. `MapCatalog.load` verifies every normalized row against the CSV and checks numeric map types/systems. It rejects another build rather than silently substituting it.

The original qualification receipts, raw HTTP responses and installed-client comparison remain in `artifacts/guide-implementation/stage0/map-catalog/`. The installed client was older; no game was launched or altered. Offline data qualification does not establish live waypoint API behavior. Future build updates must replace and qualify both files explicitly.
