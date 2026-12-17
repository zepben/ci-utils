# CI-Utils
## [6.38.0] - UNRELEASED
### Breaking Changes
* None.

### New Features
* None.

### Enhancements
* None.

### Fixes
* In zep-dev preflight, added a check to ensure sufficient values for kernel parameters `fs.inotify.max_user_watches` and `fs.inotify.max_user_preflight`.
  This is done to prevent a crashloop happening in `kube-proxy` due to watching too many files.
* `zep-dev environment create --allow-reuse` no longer fails with a server-side apply conflict when a field set by an application's chart was changed in the
  cluster since install, such as a test scaling a Deployment. Application charts are now installed with `--server-side=true --force-conflicts`, so reuse
  resets those fields to the chart's values.
* zep-dev sends the output of the tools it runs (kubectl, kind, helm, terraform, podman, `ct`, `kubeconform`) to stderr unless it reads that output itself,
  so stdout carries only zep-dev's own results. This includes the reports `zep-dev chart lint` shows.

### Notes
* None.

## [6.37.0] - 2026-11-17
### Breaking Changes
* None.

### New Features
* Added `--dart` to the version scripts (`update-version.sh`, `finalize-version.sh`) for `pubspec.yaml`, using `X.Y.Z-beta.N` pre-release versions.

### Enhancements
* None.

### Fixes
* None.

### Notes
* None.

## [6.36.0] - 2026-11-03
### Breaking Changes
* None.

### New Features
* None.

### Enhancements
* None.

### Fixes
* None.

### Notes
* None.

## [6.35.0] - 2026-10-20
### Breaking Changes
* None.

### New Features
* None.

### Enhancements
* None.

### Fixes
* None.

### Notes
* None.

## [6.34.0] - 2026-09-28
### Breaking Changes
* None.

### New Features
* None.

### Enhancements
* None.

### Fixes
* None.

### Notes
* None.

## [6.33.0] - 2026-06-23
### Breaking Changes
* None.

### New Features
* None.

### Enhancements
* None.

### Fixes
* None.

### Notes
* None.

## [6.32.0] - 2026-06-22
### Breaking Changes
* None.

### New Features
* None.

### Enhancements
* None.

### Fixes
* None.

### Notes
* None.

## [6.31.0] - 2026-05-27
### Breaking Changes
* None.

### New Features
* None.

### Enhancements
* None.

### Fixes
* None.

### Notes
* None.

## [6.30.0] - 2026-03-26
### Breaking Changes
* None.

### New Features
* None.

### Enhancements
* None.

### Fixes
* None.

### Notes
* None.

## [6.29.0] - 2026-03-25
### Breaking Changes
* None.

### New Features
* None.

### Enhancements
* None.

### Fixes
* None.

### Notes
* None.

## [6.28.0] - 2026-01-16
### Breaking Changes
* None.

### New Features
* None.

### Enhancements
* None.

### Fixes
* None.

### Notes
* None.

## [6.27.0] - 2025-12-09
### Breaking Changes
* None.

### New Features
* None.

### Enhancements
* None.

### Fixes
* None.

### Notes
* None.

## [6.26.0] - 2025-12-08
### Breaking Changes
* None.

### New Features
* None.

### Enhancements
* None.

### Fixes
* None.

### Notes
* None.

## [6.25.0] - 2025-12-01
### Breaking Changes
* None.

### New Features
* None.

### Enhancements
* None.

### Fixes
* None.

### Notes
* None.

## [6.24.0] - 2025-11-13
### Breaking Changes
* None.

### New Features
* None.

### Enhancements
* None.

### Fixes
* None.

### Notes
* None.

## [6.23.0] - 2025-09-30
### Breaking Changes
* None.

### New Features
* None.

### Enhancements
* None.

### Fixes
* None.

### Notes
* None.

## [6.22.0] - 2025-09-19
### Breaking Changes
* None.

### New Features
* None.

### Enhancements
* None.

### Fixes
* None.

### Notes
* None.

## [6.21.0] - 2025-09-16
### Breaking Changes
* None.

### New Features
* None.

### Enhancements
* Few enhancements for the Docusaurus pipeline - build script improved.

### Fixes
* None.

### Notes
* None.

## [6.20.0] - 2025-08-06
### Breaking Changes
* None.

### New Features
* None.

### Enhancements
* None.

### Fixes
* None.

### Notes
* None.

## [6.19.0] - 2025-08-05
### Breaking Changes
* None.

### New Features
* None.

### Enhancements
* None.

### Fixes
* None.

### Notes
* None.

## [6.18.0] - 2025-07-30
### Breaking Changes
* None.

### New Features
* None.

### Enhancements
* None.

### Fixes
* None.

### Notes
* None.

## [6.17.0] - 2025-07-29
### Breaking Changes
* None.

### New Features
* None.

### Enhancements
* None.

### Fixes
* None.

### Notes
* None.

## [6.16.0] - 2025-07-22
### Breaking Changes
* None.

### New Features
* None.

### Enhancements
* None.

### Fixes
* None.

### Notes
* None.

## [6.15.0] - 2025-07-17
### Breaking Changes
* None.

### New Features
* None.

### Enhancements
* None.

### Fixes
* None.

### Notes
* None.

## [6.14.0] - 2025-07-17
### Breaking Changes
* None.

### New Features
* None.

### Enhancements
* None.

### Fixes
* None.

### Notes
* None.

## [6.13.0] - 2025-07-17
### Breaking Changes
* None.

### New Features
* None.

### Enhancements
* None.

### Fixes
* None.

### Notes
* None.

## [6.12.0] - 2025-07-16
### Breaking Changes
* None.

### New Features
* None.

### Enhancements
* None.

### Fixes
* Fix sed pattern for removing 'b' from snapshots in maven builds, again.

### Notes
* None.

## [6.11.0] - 2025-07-11
### Breaking Changes
* None.

### New Features
* None.

### Enhancements
* None.

### Fixes
* Fix sed pattern for removing 'b' from snapshots in maven builds.

### Notes
* None.

## [6.10.0] - 2025-07-11
### Breaking Changes
* Change the `-SNAPSHOT` nomenclature for the snapshots in maven to `b`. This aligns with python pattern but breaks all maven snapshot builds.

### New Features
* None.

### Enhancements
* None.

### Fixes
* None.

### Notes
* None.

## [6.9.0] - 2025-07-10
### Breaking Changes
* None.

### New Features
* None.

### Enhancements
* Added debug message to indicate we're building for Docusaurus2.
* Change "skip-build" param to "--skip-build" 

### Fixes
* None.

### Notes
* None.

## [6.8.0] - 2025-07-10
### Breaking Changes
* None.

### New Features
* None.

### Enhancements
* None.

### Fixes
* None.

### Notes
* None.

## [6.7.0] - 2025-07-09
### Breaking Changes
* None.

### New Features
* Add Docusaurus pipeline, workflow and test scripts.

### Enhancements
* None.

### Fixes
* None.

### Notes
* None.

## [6.6.0] - 2025-05-16
### Breaking Changes
* None.

### New Features
* None.

### Enhancements
* None.

### Fixes
* None.

### Notes
* test.

## [6.5.0] - 2025-04-29
### Breaking Changes
* None.

### New Features
* Install GH on `pipeline-java`

### Enhancements
* None.

### Fixes
* None.

### Notes
* None.

## [6.4.0] - 2025-02-10
### Breaking Changes
* None.

### New Features
* None.

### Enhancements
* Rename version and commit labels to include the type of the container; ie `pipeline-basic-commit` or `pipeline-java-version`.

### Fixes
* None.

### Notes
* None.

## [6.3.0] - 2025-02-07
### Breaking Changes
* None.

### New Features
* None.

### Enhancements
* run() command (from `common.sh`) disables `set -e` temporarily for its run; it's needed so that it can proceed on errors.

### Fixes
* None.

### Notes
* None.

## [6.2.0] - 2025-02-06
### Breaking Changes
* None.

### New Features
* Add libxml2-utils to java pipeline container

### Enhancements
* None.

### Fixes
* None.

### Notes
* None.

## [6.1.0] - 2025-02-05
### Breaking Changes
* None

### New Features
* None.

### Enhancements
* Clear the release branch if it exists during release checks.
* Add labels to the pipeline containers

### Fixes
* None.

### Notes
* None.

## [6.0.0] - October 24, 2024
### Breaking Changes
* Rebuild the way containers are created - all containers are latest + tag; only tag if in testing.

### New Features
* None.

### Enhancements
* None.

### Fixes
* None.

### Notes
* None.

## [5.7.5] - October 4, 2024 
### Breaking Changes
* None.

### New Features
* None.

### Enhancements
* None.

### Fixes
* Variable type fixed for version comparison.

### Notes
* None.

