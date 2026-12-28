# Individually addressed exits from buildings

This is an opt-in experiment for external script seats. The default remains one
primary order per carrier. A repeated ungarrison action can reserve a building
before later instructions name other workers inside it. In one local diagnostic
window, several different workers in the same building were requested on a
single scan. A rejection here does not by itself imply that leaving was safe,
that the exit tile was free, or that the script intended to send the worker to
a resource.

Set `systems.construction.passenger_exits` to `true` in an isolated opening,
using the same opening for both the world and the host. It does not enable
`independent_rally`. Never change a pinned profile in place.

* Selecting all occupants at once still emits one ordinary unload. With a
  partial selection the first named occupant reserves the building. Further
  distinct named occupants can follow that order, in the order selected.
  A second selection of a reserved occupant cannot release anyone else.
* A building can use multiple primary channels only for individually addressed
  exits. A train order, an unaddressed unload or another primary order restores
  the ordinary conflict rule. Transport ships keep their existing behavior.
  A duplicate target conflicts with its own duplicate at the world boundary.
* The ordinary exit and placement checks still run for each target. Each order
  has its own receipt. A worker that stayed inside cannot start a follow-up task
  outside. Same-scan rally work is a separate approximation.
* Scripts using the additional channels record
  `order:multiple-passenger-exits`. Strict execution refuses the approximation.
  The native command ABI cannot represent these channels. Affected command
  batches run in Python and are counted as `passenger-exits` in its report.
* The opening and serialized construction settings distinguish the enabled
  variant. Keep existing replays and studies with their original code and
  settings. This experiment is ineligible for training. It does not establish
  the original game's behavior.

Run `python -m unittest sim.tests.test_passenger_exits sim.tests.test_host_rally`.
Set `SIM_NATIVE_TEST_LIBRARY` to a reviewed, compatible native library to
include the reference fallback check.
