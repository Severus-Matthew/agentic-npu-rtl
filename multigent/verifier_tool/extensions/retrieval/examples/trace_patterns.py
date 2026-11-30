"""Independent trace checks that make no assumption about transport or packing."""


async def drive_after_observed_phase(wait_for, pulse, *, sequence, max_cycles):
    """Each wait must sample the settled public phase in the current job.

    wait_for(phase, max_cycles) returns a Boolean. pulse(event) drives a
    contract-defined input on the legal drive edge and returns after its
    receiving edge. The caller starts independent capture before driving.
    """
    for phase, event in sequence:
        if not await wait_for(phase, max_cycles):
            raise AssertionError(f"Prerequisite phase was not observed: {phase}")
        await pulse(event)


def check_completed_payloads(accepted, completed, *, golden, identity):
    """Check a public job trace when exactly one result is required per job.

    Bind identity to a public tag or a transaction ordinal assigned according
    to accepted ordering, with its reset epoch. Decode the observed payload
    separately at its qualifying interface event. golden receives an accepted
    logical input only; expected output never comes from the completed record.
    Split frames, aborted jobs and numerical tolerances require contract rules
    before applying this example.
    """
    expected = {}
    for record in accepted:
        key = identity(record)
        if key in expected:
            raise AssertionError(f"Duplicate accepted identity: {key}")
        expected[key] = golden(record["inputs"])
    if not expected:
        raise AssertionError("No accepted jobs to check")
    for record in completed:
        key = identity(record)
        if key not in expected:
            raise AssertionError(f"Unexpected or duplicate completion: {key}")
        if record["payload"] != expected.pop(key):
            raise AssertionError(f"Output payload differs from independent golden: {key}")
    if expected:
        raise AssertionError(f"Missing completions: {list(expected)}")
