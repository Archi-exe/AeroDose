## Summary

<!-- Briefly explain what changed and why. -->

## Related Issue(s)

Closes #

## Type of Change

- [ ] Bug fix
- [ ] New feature
- [ ] Refactor / modularization (no intended behavior change)
- [ ] Documentation / repository hygiene
- [ ] Firmware (`firmware/aerochip/`)
- [ ] Simulator / ML data pipeline

## Checklist

- [ ] Updated `CHANGELOG.md` (newest-first, including **why**)
- [ ] No secrets, `data/*.csv`, `data/*.db*`, or `secrets.h` included
- [ ] Simulated vs. physical telemetry boundaries (`is_simulated`) remain accurate
- [ ] Python syntax & unit tests pass (`python3 -m unittest discover -s tests -v`)
- [ ] JS syntax checks pass (`node --check ...`) if frontend files changed
- [ ] Bumped `?v=` cache-buster query params if `aerodose-theme.css` / `.js` changed
