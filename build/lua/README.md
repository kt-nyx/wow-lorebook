# Addon Data Bundle

The bundle stage writes JSON under `artifacts/runs/<run-id>/build/lua/`. Compile it into an offline addon archive from the repository root.

```text
python -m pipeline.addon.package_runtime <bundle-directory> <archive.zip> --interface <retail-interface> --preview
```

Pass the interface number reported by the supported Retail client. A preview is marked in the addon UI. To package approved content, pass `--approval <approval.json>` in place of `--preview`. The archive's sibling JSON receipt identifies the content and archive by their fingerprints. Client testing approves the exact archive identified by that receipt.

For the structured `guide_bundle.v2` route, prepare a review directory first. A guide preview additionally requires its exact authoring receipt:

```text
python -m pipeline.addon.package_runtime <review-directory>/bundle <archive.zip> --interface <recorded-interface> --preview --authoring-receipt <review-directory>/authoring-receipt.json
```

Use the interface in that package's `runtime-profile.json`; a changed target needs a new package. Approved guide packaging uses `--approval <review-directory>/bundle_approval.json` instead of `--preview`. The versioned guide receipt records actual-client qualification as `not_run`; offline packaging does not install or launch the addon. See the [structured-guide workflow](../../docs/development.md#structured-guide-inspection-and-approval) for incomplete inspections, explicit page selection and genuine human approval.

- `manifest.json` tracks schema version and counts.
- `zones/` contains zone page payloads.
- `instances/` contains instance page payloads.
- `lookup/` contains location cards and glossary references.
- `nav/index.json` contains zone-to-instance edges.

See the [development guide](../../docs/development.md#from-sources-to-bundle) for the authoring flow and validation reports.
