"""Shared export layout for the physical settings stored on a drag zone Empty."""


# Order matches the two float4 records in ZonePhysics_<namespace>.buf.
# The last two components of the second record are reserved and valid.
ZONE_PHYSICS_FIELDS = (
    ("grab_damping", "phys_grab_damping", 0.86),
    ("grab_spring", "phys_grab_spring", 0.176),
    ("release_damping", "phys_release_damping", 0.96),
    ("release_spring", "phys_release_spring", 0.055),
    ("target_follow", "phys_release_kick", 0.12),
    ("release_kick", "phys_target_follow", 1.10),
)


def zone_physics_values(node, settings=None):
    """Resolve local values and the initial values for an old project."""
    legacy = settings is None or not getattr(node, "zone_physics_migrated", False)
    damping_scale = 1.0
    if legacy and settings is not None:
        # Old zone damping replaced the global multiplier. Fold that override
        # into the two local damping coefficients so the global multiplier can
        # now affect every zone while retaining the old steady-state damping.
        override = float(getattr(settings, "damping", 0.0))
        global_multiplier = float(getattr(node, "mult_damping", 1.0))
        if override > 0.0:
            damping_scale = override / (global_multiplier if global_multiplier > 0.0 else 1.0)

    values = []
    for field, old_field, default in ZONE_PHYSICS_FIELDS:
        value = default
        if legacy:
            value = float(getattr(node, old_field, default))
            if value <= 0.0:
                value = default
            if field in ("grab_damping", "release_damping"):
                value *= damping_scale
        if settings is not None:
            is_set = getattr(settings, "is_property_set", None)
            if not legacy or is_set is None or is_set(field):
                value = float(getattr(settings, field, value))
        values.append(value)
    return tuple(values)


def zone_physics_rows(node, settings=None):
    values = zone_physics_values(node, settings)
    return (values[:4], (*values[4:], 0.0, 1.0))
