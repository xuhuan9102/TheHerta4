// Real-time capsule bodies for the already resolved bone palette.
Buffer<float4> ObjectCB : register(t96);
Buffer<float4> Capsules : register(t97);
Buffer<int> Followers : register(t98);
Buffer<float> AirDrag : register(t99);
Buffer<float4> JointOptions : register(t108);
Texture1D<float4> IniParams : register(t120);
RWBuffer<float4> State : register(u6);
RWBuffer<float> Palette : register(u7);

#ifndef SSMT_PHYSICS_BODIES
#define SSMT_PHYSICS_BODIES 32
#endif
#ifndef SSMT_PHYSICS_LINKS
#define SSMT_PHYSICS_LINKS 32
#endif
static const uint MaxBodies = SSMT_PHYSICS_BODIES;
static const uint MaxSoftLinks = SSMT_PHYSICS_LINKS;
static const uint ActorRows = 6;
static const float SolverParamsTag = 27148.0;
static const float AirParamsTag = 27149.0;
static const float JointParamsTag = 27150.0;

struct Body
{
    float3 position;
    float4 rotation;
    float3 velocity;
    float3 angular;
    float3 target;
    float4 targetRotation;
    float3 localAxis;
    float3 head;
    float inverseMass;
    float3 inverseInertia;
    float radius;
    float halfSegment;
    int parent;
    uint mode;
    float damping;
    float stiffness;
    float staticFriction;
    float dynamicFriction;
    float restitution;
    float airDrag;
    float gravityScale;
    float angleLimit;
    float twistLimit;
#if SSMT_PHYSICS_SPRING
    float3 contactLever;
    bool linked;
#else
    float recoveryGap;
#endif
    uint groupLayers;
    uint collisionLayers;
    float3 boxHalf;
    float boxCorner;
    float3 boxSide;
    float contact;
    float3 contactForce;
    bool blockDeepOverlap;
    float3 contactCorrection;
#if SSMT_PHYSICS_COMPOUND
    uint meshFirst, meshCount;
    float meshScale;
    float3 inertiaCross;
#endif
};

#if SSMT_PHYSICS_BODIES > 32 || SSMT_PHYSICS_COMPOUND
// Dense rigs would exceed the DX11 per-thread temporary register limit.
groupshared Body bodies[MaxBodies];
#endif

bool groups_allow(Body a, Body b)
{
    // A pair collides only when each body watches a layer the other one lives on.
    return (a.collisionLayers & b.groupLayers) != 0u
        && (b.collisionLayers & a.groupLayers) != 0u;
}

float3 rotate(float4 q, float3 v)
{
    return v + 2.0 * cross(q.xyz, cross(q.xyz, v) + q.w * v);
}

float4 conjugate(float4 q)
{
    return float4(-q.xyz, q.w);
}

float4 multiply(float4 a, float4 b)
{
    return float4(a.w * b.xyz + b.w * a.xyz + cross(a.xyz, b.xyz),
                  a.w * b.w - dot(a.xyz, b.xyz));
}

float4 basis_rotation(float3 x, float3 y)
{
    x = normalize(x);
    y = normalize(y - x * dot(x, y));
    float3 z = cross(x, y);
    float4 q;
    float trace = x.x + y.y + z.z;
    if (trace > 0.0)
        q = float4(y.z - z.y, z.x - x.z, x.y - y.x, 1.0 + trace);
    else if (x.x > y.y && x.x > z.z)
        q = float4(1.0 + x.x - y.y - z.z, x.y + y.x, x.z + z.x, y.z - z.y);
    else if (y.y > z.z)
        q = float4(x.y + y.x, 1.0 + y.y - x.x - z.z, y.z + z.y, z.x - x.z);
    else
        q = float4(x.z + z.x, y.z + z.y, 1.0 + z.z - x.x - y.y, x.y - y.x);
    return normalize(q);
}

float3 rotation_error(float4 target, float4 current)
{
    float4 delta = multiply(target, conjugate(current));
    if (delta.w < 0.0)
        delta = -delta;
    float lengthV = length(delta.xyz);
    return lengthV > 1e-6 ? delta.xyz * (2.0 * atan2(lengthV, delta.w) / lengthV) : 2.0 * delta.xyz;
}

float4 advance_rotation(float4 rotation, float3 displacement)
{
    float angle = length(displacement);
    if (angle < 1e-6)
        return rotation;
    float halfAngle = 0.5 * angle;
    return normalize(multiply(float4(displacement * (sin(halfAngle) / angle), cos(halfAngle)), rotation));
}

float2 capsule_inverse_inertia(float mass, float radius, float halfSegment)
{
    // Sum a cylinder and two hemispheres about the capsule center of mass.
    float crown = mass * ((2.0 / 3.0) * radius) / (halfSegment + (2.0 / 3.0) * radius);
    float cylinder = mass - crown;
    float r2 = radius * radius;
    float axial = (0.5 * cylinder + 0.4 * crown) * r2;
    float transverse = cylinder * (0.25 * r2 + halfSegment * halfSegment / 3.0)
        + crown * (0.4 * r2 + halfSegment * halfSegment + 0.75 * halfSegment * radius);
    return rcp(max(float2(axial, transverse), 1e-8));
}

float3 axis_of(Body body)
{
    return rotate(body.rotation, body.localAxis);
}

float3x3 box_axes(Body body)
{
    float3 y = axis_of(body);
    float3 side = rotate(body.rotation, body.boxSide);
    float3 x = normalize(side - y * dot(side, y));
    return float3x3(x, y, cross(x, y));
}

#if SSMT_PHYSICS_SPRING
// Conservative world extents. Reuse them across every collider and self
// pair in this substep. Impulses do not change the shapes until projection.
float3 contact_extent(Body body)
{
#if SSMT_PHYSICS_COMPOUND
    if (body.meshCount > 0u)
        return body.radius.xxx;
#endif
    if (body.boxHalf.x > 0.0)
        return mul(body.boxHalf - body.boxCorner, abs(box_axes(body))) + body.boxCorner;
    return abs(axis_of(body)) * body.halfSegment + body.radius;
}
#endif

float3 inverse_inertia(Body body, float3 load)
{
    if (body.mode != 2)
        return 0.0;
#if SSMT_PHYSICS_COMPOUND
    if (body.meshCount > 0u)
    {
        float3 v = rotate(conjugate(body.rotation), load);
        float3 crossTerms = body.inertiaCross;
        return rotate(body.rotation, v * body.inverseInertia + float3(
            crossTerms.x * v.y + crossTerms.y * v.z,
            crossTerms.x * v.x + crossTerms.z * v.z,
            crossTerms.y * v.x + crossTerms.z * v.y));
    }
#endif
    if (body.boxHalf.x > 0.0)
    {
        float3x3 axes = box_axes(body);
        return mul(mul(axes, load) * body.inverseInertia, axes);
    }
    float3 axis = axis_of(body);
    return body.inverseInertia.y * load
        + axis * dot(load, axis) * (body.inverseInertia.x - body.inverseInertia.y);
}

void closest_points(float3 a, float3 aEnd, float3 b, float3 bEnd,
                    out float3 nearA, out float3 nearB)
{
    float3 u = aEnd - a, v = bEnd - b, w = a - b;
    float uu = dot(u, u), vv = dot(v, v), uv = dot(u, v);
    float uw = dot(u, w), vw = dot(v, w);
    float s = 0.0, t = 0.0;
    float determinant = uu * vv - uv * uv;
    if (uu < 1e-10)
        t = vv < 1e-10 ? 0.0 : saturate(vw / vv);
    else if (vv < 1e-10)
        s = saturate(-uw / uu);
    else
    {
        s = determinant > 1e-10 ? saturate((uv * vw - uw * vv) / determinant) : 0.0;
        t = (uv * s + vw) / vv;
        if (t < 0.0 || t > 1.0)
        {
            t = saturate(t);
            s = saturate((uv * t - uw) / uu);
        }
    }
    nearA = a + u * s;
    nearB = b + v * t;
}

float3 parallel_contact(float3 pa, float3 pb, float3 offset, float3 u, float3 v)
{
    float3 midpoint = (pa + pb) * 0.5;
    if (dot(u,u) < 1e-10 || dot(v,v) < 1e-10)
        return midpoint;
    float3 axisA = normalize(u), axisB = normalize(v);
    float alignment = dot(axisA, axisB);
    float parallel = smoothstep(0.92, 0.995, abs(alignment));
    if (parallel == 0.0)
        return midpoint;
    // Use the middle of the shared span when closest points can slide along parallel axes.
    float3 axis = normalize(axisA + (alignment < 0.0 ? -axisB : axisB));
    float center = dot(offset, axis);
    float halfA = abs(dot(u, axis)), halfB = abs(dot(v, axis));
    float low = max(-halfA, center - halfB), high = min(halfA, center + halfB);
    if (low >= high)
        return midpoint;
    float middle = (low + high) * 0.5;
    float3 pA = axisA * clamp(middle / dot(axisA, axis), -length(u), length(u));
    float3 pB = offset + axisB * clamp((middle - center) / dot(axisB, axis), -length(v), length(v));
    return lerp(midpoint, (pA + pB) * 0.5, parallel);
}

// Velocity change at the contact per unit impulse along direction (J M^-1 J^T).
float contact_inverse_mass(Body a, Body b, float3 leverA, float3 leverB, float3 direction,
                           out float3 spinA, out float3 spinB)
{
    float3 armA = cross(leverA, direction), armB = cross(leverB, direction);
    spinA = inverse_inertia(a, armA);
    spinB = inverse_inertia(b, armB);
    return a.inverseMass + b.inverseMass + max(0.0, dot(armA, spinA) + dot(armB, spinB));
}

void apply_contact_impulse(inout Body a, inout Body b, float3 leverA, float3 leverB,
                           float3 normal, float depth, float fieldRadius, float strength, float stepTime,
                           bool block)
{
    float fade = block ? 1.0 : 1.0 - smoothstep(0.25, 0.5, depth);
    float response = smoothstep(0.0, 0.25, depth) * fade;
    float3 relative = a.velocity + cross(a.angular, leverA) - b.velocity - cross(b.angular, leverB);
    float3 spinA, spinB;
    float invNormalMass = contact_inverse_mass(a, b, leverA, leverB, normal, spinA, spinB);
    float vn = dot(relative, normal);

    // Implicit, critically damped spring through the authored force/depth curve.
    // h*omega = h*sqrt(k/m), k = F / penetration. Only push, never pull.
    float force = strength * response;
    float penetration = max(depth * fieldRadius, 1e-6);
    float hOmega = stepTime * sqrt(force * invNormalMass / penetration);
    float damping = hOmega * (2.0 + hOmega);
    float springImpulse = stepTime * force / (1.0 + damping);
    float normalImpulse = max(0.0, springImpulse - damping * vn / ((1.0 + damping) * invNormalMass));
    // Do not bounce on the small approach velocity gravity generates every step.
    float threshold = max(0.25, 2.0 * 9.81 * stepTime);
    float impact = smoothstep(threshold, 2.0 * threshold, -vn);
    float rebound = (1.0 + min(a.restitution, b.restitution)) * impact * fade;
    normalImpulse = max(normalImpulse, -vn * rebound / invNormalMass);
    a.angular += spinA * normalImpulse;
    b.angular -= spinB * normalImpulse;

    // Solve Coulomb friction after the normal impulse, including its torque.
    relative += normalImpulse * (cross(spinA, leverA) + cross(spinB, leverB));
    float3 tangent = relative - normal * dot(relative, normal);
    float tangentSpeed = length(tangent);
    float3 impulse = normalImpulse * normal;
    if (tangentSpeed > 1e-6 && normalImpulse > 0.0)
    {
        tangent /= tangentSpeed;
        float required = tangentSpeed / contact_inverse_mass(a, b, leverA, leverB, tangent, spinA, spinB);
        float peak = sqrt(a.staticFriction * b.staticFriction) * normalImpulse;
        float friction = required <= peak ? required
            : min(required, sqrt(a.dynamicFriction * b.dynamicFriction) * normalImpulse);
        impulse -= friction * tangent;
        a.angular -= friction * spinA;
        b.angular += friction * spinB;
    }
    a.contactForce += impulse / stepTime;
    b.contactForce -= impulse / stepTime;
    a.velocity += impulse * a.inverseMass;
    b.velocity -= impulse * b.inverseMass;
    if (a.contact >= 0.0) a.contact = max(a.contact, response);
    if (b.contact >= 0.0) b.contact = max(b.contact, response);
#if SSMT_PHYSICS_SPRING
    // Keep the deepest contact plane for the final pivot projection. All
    // contacts still contribute impulses and friction above. Split a self
    // contact between both bodies in proportion to their inverse masses.
    float share = block ? penetration / (a.inverseMass + b.inverseMass)
                        : stepTime * max(0.0, springImpulse - normalImpulse);
    float pushA = share * a.inverseMass, pushB = share * b.inverseMass;
    if (pushA * pushA > dot(a.contactCorrection, a.contactCorrection))
    {
        a.contactCorrection = normal * pushA;
        a.contactLever = leverA;
    }
    if (pushB * pushB > dot(b.contactCorrection, b.contactCorrection))
    {
        b.contactCorrection = -normal * pushB;
        b.contactLever = leverB;
    }
#else
    // As a collider backs out, resolve residual overlap without adding kinetic
    // energy. The integration pass bounds this shift and excludes it from velocity.
    float shift = stepTime * max(0.0, springImpulse - normalImpulse);
    if (block)
        shift += 0.7 * max(0.0, depth - 0.25) * fieldRadius / (a.inverseMass + b.inverseMass);
    a.contactCorrection += normal * (shift * a.inverseMass);
    b.contactCorrection -= normal * (shift * b.inverseMass);
#endif
}

struct Contact
{
    float3 normal;
    float3 leverA;
    float3 leverB;
    float depth;
    float radius;
};

Contact capsule_contact(Body a, Body b)
{
    float3 u = axis_of(a) * a.halfSegment;
    float3 v = axis_of(b) * b.halfSegment;
    float3 offset = b.position - a.position;
    float sumRadius = a.radius + b.radius;
    float3 gap = max(abs(offset) - abs(u) - abs(v), 0.0);
    if (dot(gap, gap) >= sumRadius * sumRadius)
        return (Contact)0;
    float3 pa, pb;
    closest_points(-u, u, offset-v, offset+v, pa, pb);
    float3 delta = pa - pb;
    float distance = length(delta);
    float penetration = sumRadius - distance;
    float radius = a.mode != 2 ? a.radius : b.mode != 2 ? b.radius : min(a.radius, b.radius);
    if (penetration <= 0.0)
        return (Contact)0;
    float offsetLength = length(offset);
    float3 normal = distance > 1e-6 ? delta / distance
        : offsetLength > 1e-6 ? -offset / offsetLength : float3(1, 0, 0);
    float3 contact = parallel_contact(pa, pb, offset, u, v) + 0.5 * (b.radius - a.radius) * normal;
    Contact result = { normal, contact, contact - offset, penetration / radius, radius };
    return result;
}

float box_distance(float3 location, float3 halfExtent)
{
    float3 delta = abs(location) - halfExtent;
    return length(max(delta, 0.0)) + min(0.0, max(delta.x, max(delta.y, delta.z)));
}

// A capsule lying across a face can bear load at both ends. Clip the projected
// segment to the face and combine the two pressures at their weighted center.
// Keep the closest point for a rounded edge or a single touching end.
float3 capsule_face_point(float3 center, float3 axis, float3 core, float3 normal,
                          float radius, float3 closest)
{
    float3 face = step(0.99999, abs(normal));
    if (!any(face) || dot(axis, axis) < 1e-12)
        return closest;
    float3 extent = core + face * (abs(center) + abs(axis));
    float3 invAxis = rcp(max(abs(axis), 1e-8));
    float3 lo = (-extent - center * sign(axis)) * invAxis;
    float3 hi = ( extent - center * sign(axis)) * invAxis;
    float start = max(-1.0, max(lo.x, max(lo.y, lo.z)));
    float end = min(1.0, min(hi.x, min(hi.y, hi.z)));
    if (start >= end)
        return closest;
    float3 middle = center + axis * (0.5 * (start + end));
    float3 span = axis * (0.5 * (end - start));
    float halfDrop = dot(normal, span);
    float midDepth = radius + dot(abs(normal), core) - dot(normal, middle);
    return midDepth > abs(halfDrop) ? middle - span * (halfDrop / max(midDepth, 1e-6)) : closest;
}

Contact capsule_box_contact(Body capsule, Body box)
{
    float3x3 axes = box_axes(box);
    float3 center = mul(axes, capsule.position - box.position);
    float3 axis = mul(axes, axis_of(capsule) * capsule.halfSegment);
    float3 gap = max(abs(center) - abs(axis) - box.boxHalf, 0.0);
    if (dot(gap, gap) >= capsule.radius * capsule.radius)
        return (Contact)0;

    // Distance to a convex rounded box is convex along the capsule segment.
    float3 core = box.boxHalf - box.boxCorner;
    float low = -1.0, high = 1.0;
    [loop] for (uint i = 0; i < 12u; ++i)
    {
        float left = (2.0 * low + high) / 3.0;
        float right = (low + 2.0 * high) / 3.0;
        float first = box_distance(center + left * axis, core);
        float second = box_distance(center + right * axis, core);
        if (abs(first - second) < 1e-6)
        {
            low = left;
            high = right;
        }
        else if (first < second)
            high = right;
        else
            low = left;
    }
    float3 location = center + (0.5 * (low + high)) * axis;
    float3 outside = location - clamp(location, -core, core);
    float outsideLength = length(outside);
    float penetration = capsule.radius + box.boxCorner - box_distance(location, core);
    float fieldRadius = capsule.mode == 2 ? min(box.boxHalf.x, box.boxHalf.z) : capsule.radius;
    if (penetration <= 0.0)
        return (Contact)0;
    float3 normal;
    if (outsideLength > 1e-6)
        normal = outside / outsideLength;
    else
    {
        float3 distanceToFace = core - abs(location);
        float3 signs = 2.0 * step(0.0, location) - 1.0;
        if (distanceToFace.x <= min(distanceToFace.y, distanceToFace.z))
            normal = float3(signs.x, 0, 0);
        else if (distanceToFace.y <= distanceToFace.z)
            normal = float3(0, signs.y, 0);
        else
            normal = float3(0, 0, signs.z);
    }
    float3 support = capsule_face_point(center, axis, core, normal, capsule.radius + box.boxCorner, location);
    float supportDepth = penetration - dot(normal, support - location);
    float3 contact = support + normal * (0.5 * supportDepth - capsule.radius);
    float3 leverBox = mul(contact, axes);
    float3 leverCapsule = mul(contact - center, axes);
    Contact result = { mul(normal, axes), leverCapsule, leverBox, penetration / fieldRadius, fieldRadius };
    return result;
}

bool separating_axis(float3 axis, float3 delta, float3x3 axesA, float3 coreA, float3x3 axesB, float3 coreB,
                     float rounding, inout float bestSeparation, inout float3 bestNormal)
{
    float length2 = dot(axis, axis);
    if (length2 < 1e-8)
        return false;
    axis *= rsqrt(length2);
    float distance = dot(delta, axis);
    float separation = abs(distance)
        - dot(abs(mul(axesA, axis)), coreA)
        - dot(abs(mul(axesB, axis)), coreB);
    if (separation >= rounding)
        return true;
    if (separation > bestSeparation)
    {
        bestSeparation = separation;
        bestNormal = distance < 0.0 ? -axis : axis;
    }
    return false;
}

float3 closest_box_point(float3 fromCenter, float3x3 axes, float3 core)
{
    return mul(clamp(mul(axes, fromCenter), -core, core), axes);
}

float3 box_feature(float3 fromCenter, float3 direction, float3x3 axes, float3 core)
{
    float3 local = clamp(mul(axes, fromCenter), -core, core);
    float3 normal = mul(axes, direction);
    float3 towards = (2.0 * step(0.0, normal) - 1.0) * core;
    // Keep nearly parallel contact coordinates inside the face instead of switching corners.
    return mul(lerp(local, towards, smoothstep(0.0, 0.075, abs(normal))), axes);
}

Contact box_contact(Body a, Body b)
{
    float3 delta = a.position - b.position;
    float reach = length(a.boxHalf) + length(b.boxHalf);
    if (dot(delta, delta) >= reach * reach)
        return (Contact)0;

    float3x3 axesA = box_axes(a), axesB = box_axes(b);
    float3 coreA = a.boxHalf - a.boxCorner, coreB = b.boxHalf - b.boxCorner;
    float rounding = a.boxCorner + b.boxCorner;
    float separation = -1e20;
    float3 normal = 0.0;
    [loop] for (uint i = 0; i < 3u; ++i)
    {
        if (separating_axis(axesA[i], delta, axesA, coreA, axesB, coreB, rounding, separation, normal))
            return (Contact)0;
        if (separating_axis(axesB[i], delta, axesA, coreA, axesB, coreB, rounding, separation, normal))
            return (Contact)0;
        [loop] for (uint j = 0; j < 3u; ++j)
            if (separating_axis(cross(axesA[i], axesB[j]), delta, axesA, coreA, axesB, coreB,
                                rounding, separation, normal))
                return (Contact)0;
    }

    float3 pointA = box_feature(-0.5 * delta, -normal, axesA, coreA);
    float3 pointB = box_feature(0.5 * delta, normal, axesB, coreB);
    if (separation > 0.0)
    {
        // Refine the gap between disjoint cores to account for rounded corners.
        [loop] for (uint iteration = 0; iteration < 8u; ++iteration)
        {
            pointB = closest_box_point(delta + pointA, axesB, coreB);
            pointA = closest_box_point(pointB - delta, axesA, coreA);
        }
        float3 gap = delta + pointA - pointB;
        float distance = length(gap);
        if (distance >= rounding)
            return (Contact)0;
        if (distance > 1e-6)
            normal = gap / distance;
        separation = distance;
    }
    float3 colliderHalf = a.mode == 2 ? b.boxHalf : a.boxHalf;
    float radius = min(colliderHalf.x, colliderHalf.z);
    float3 leverB = 0.5 * (delta + pointA + pointB + normal * (b.boxCorner - a.boxCorner));
    Contact result = { normal, leverB - delta, leverB, (rounding - separation) / radius, radius };
    return result;
}


#if SSMT_PHYSICS_COMPOUND
// One convex hull per body: the record points at a single piece.
bool valid_compound(uint first, uint count, uint floorRow, uint rows)
{
    // A body without a collision mesh keeps its primitive shape.
    if (count == 0u)
        return true;
    if (count != 1u)
        return false;
    if (first < floorRow || first >= rows || rows - first < 2u)
        return false;
    float4 bound = JointOptions[first];
    float4 spec = JointOptions[first + 1u];
    if (!all(isfinite(bound)) || bound.w <= 0.0 || !all(isfinite(spec)) || spec.x < 4.0 || spec.x > 512.0)
        return false;
    uint edgeStart = first + 2u + (uint)spec.x;
    if (spec.z < 0.0 || spec.z > 1530.0 || spec.w != (float)edgeStart)
        return false;
    return edgeStart + (uint)spec.z <= rows;
}

float shape_bound(Body body)
{
    if (body.meshCount > 0u)
        return body.radius;
    return body.boxHalf.x > 0.0 ? length(body.boxHalf) : body.radius + body.halfSegment;
}

float3 piece_center(Body body, uint piece)
{
    return body.position + (piece == 0u ? 0.0 :
        rotate(body.rotation, JointOptions[piece].xyz * body.meshScale));
}

float piece_bound(Body body, uint piece)
{
    return piece == 0u ? shape_bound(body) : JointOptions[piece].w * body.meshScale;
}

float3 piece_support(Body body, uint piece, float3 direction)
{
    if (piece != 0u)
    {
        float3 local = rotate(conjugate(body.rotation), direction);
        uint count = (uint)JointOptions[piece + 1u].x;
        float3 best = JointOptions[piece + 2u].xyz;
        float furthest = dot(best, local);
        [loop] for (uint i = 1u; i < count; ++i)
        {
            float3 candidate = JointOptions[piece + 2u + i].xyz;
            float projection = dot(candidate, local);
            if (projection > furthest)
            {
                best = candidate;
                furthest = projection;
            }
        }
        return body.position + rotate(body.rotation, best * body.meshScale);
    }
    if (body.boxHalf.x > 0.0)
    {
        float3x3 axes = box_axes(body);
        float3 projection = mul(axes, direction);
        float3 signs = 2.0 * step(0.0, projection) - 1.0;
        return body.position + mul(signs * (body.boxHalf - body.boxCorner), axes)
            + direction * body.boxCorner;
    }
    float3 axis = axis_of(body);
    float projection = dot(axis, direction);
    float side = projection < 0.0 ? -1.0 : 1.0;
    return body.position + axis * (body.halfSegment * side) + direction * body.radius;
}

float3 minkowski_support(Body a, uint i, Body b, uint j, float3 direction)
{
    return piece_support(a, i, direction) - piece_support(b, j, -direction);
}

float3 perpendicular(float3 axis)
{
    return cross(axis, abs(axis.x) > abs(axis.y) ? float3(0, 1, 0) : float3(1, 0, 0));
}

void gjk_line(float3 a, float3 b, inout uint count, out float3 direction)
{
    float3 edge = b - a;
    float3 toward = -a;
    if (dot(edge, toward) > 0.0)
    {
        count = 2u;
        direction = cross(cross(edge, toward), edge);
        if (dot(direction, direction) < 1e-20)
            direction = perpendicular(edge);
    }
    else
    {
        count = 1u;
        direction = toward;
    }
}

void gjk_triangle(float3 a, inout float3 b, inout float3 c, inout uint count, out float3 direction)
{
    float3 ab = b - a, ac = c - a, ao = -a;
    float3 normal = cross(ab, ac);
    if (dot(cross(normal, ac), ao) > 0.0)
    {
        if (dot(ac, ao) > 0.0)
            b = c;
        gjk_line(a, b, count, direction);
    }
    else if (dot(cross(ab, normal), ao) > 0.0)
        gjk_line(a, b, count, direction);
    else
    {
        count = 3u;
        direction = normal;
        if (dot(normal, ao) < 0.0)
        {
            float3 temp = b;
            b = c;
            c = temp;
            direction = -normal;
        }
    }
}

float3 outer_face(float3 a, float3 b, float3 c, float3 opposite)
{
    float3 n = cross(b - a, c - a);
    return dot(n, opposite - a) > 0.0 ? -n : n;
}

bool gjk_intersects(Body first, uint i, Body second, uint j, float3 initial, out float4x3 tetra)
{
    float3 direction = dot(initial, initial) < 1e-12 ? float3(1, 0, 0) : normalize(initial);
    float3 a = minkowski_support(first, i, second, j, direction), b = 0.0, c = 0.0, d = 0.0;
    uint count = 1u;
    direction = -a;
    tetra = 0.0;
    [loop] for (uint iteration = 0u; iteration < 24u; ++iteration)
    {
        float square = dot(direction, direction);
        if (square < 1e-24)
            return false;
        direction *= rsqrt(square);
        float3 p = minkowski_support(first, i, second, j, direction);
        if (dot(p, direction) <= 1e-6)
            return false;
        if (distance(p, a) < 1e-7 || (count > 1u && distance(p, b) < 1e-7)
            || (count > 2u && distance(p, c) < 1e-7))
            return false;
        d = c;
        c = b;
        b = a;
        a = p;
        if (count == 1u)
            gjk_line(a, b, count, direction);
        else if (count == 2u)
            gjk_triangle(a, b, c, count, direction);
        else
        {
            float3 faceABC = outer_face(a, b, c, d);
            float3 faceACD = outer_face(a, c, d, b);
            float3 faceADB = outer_face(a, d, b, c);
            if (dot(faceABC, -a) > 1e-11)
                gjk_triangle(a, b, c, count, direction);
            else if (dot(faceACD, -a) > 1e-11)
            {
                b = c;
                c = d;
                gjk_triangle(a, b, c, count, direction);
            }
            else if (dot(faceADB, -a) > 1e-11)
            {
                c = b;
                b = d;
                gjk_triangle(a, b, c, count, direction);
            }
            else
            {
                if (abs(dot(faceABC, d - a)) < 1e-12)
                    return false;
                tetra = float4x3(a, b, c, d);
                return true;
            }
        }
    }
    return false;  // A bounded no-contact fallback is safer than an unstable impulse.
}

// Only the winning normal needs a center of pressure. Keep the extreme
// points for GJK and depth, then weight nearby supports for the torque arm.
float3 support_center(Body body, uint piece, float3 direction, float3 tip, float penetration)
{
    if (piece != 0u)
    {
        float3 local = rotate(conjugate(body.rotation), direction);
        float peak = dot(tip - body.position, direction) / body.meshScale;
        float band = max(1e-6, min(penetration / body.meshScale, 0.05 * JointOptions[piece].w));
        float3 sum = 0.0;
        float weight = 0.0;
        uint count = (uint)JointOptions[piece + 1u].x;
        [loop] for (uint i = 0u; i < count; ++i)
        {
            float3 vertex = JointOptions[piece + 2u + i].xyz;
            float w = saturate(1.0 - (peak - dot(vertex, local)) / band);
            sum += w * vertex;
            weight += w;
        }
        return weight > 0.0 ? body.position + rotate(body.rotation, sum * (body.meshScale / weight)) : tip;
    }
    if (body.boxHalf.x > 0.0)
    {
        float3x3 axes = box_axes(body);
        float3 core = body.boxHalf - body.boxCorner;
        float3 drop = mul(axes, direction) * core;
        float3 side = clamp(drop / max(penetration - abs(drop), 1e-6), -1.0, 1.0);
        return body.position + mul(side * core, axes) + direction * body.boxCorner;
    }
    float3 span = axis_of(body) * body.halfSegment;
    float drop = dot(span, direction);
    float side = clamp(drop / max(penetration - abs(drop), 1e-6), -1.0, 1.0);
    return body.position + span * side + direction * body.radius;
}

void contact_direction(Body a, uint i, Body b, uint j, float3 delta, float3 direction,
                       inout float distanceOut, inout float3 normal, inout float3 tipA, inout float3 tipB)
{
    float square = dot(direction, direction);
    if (square < 1e-16)
        return;
    direction *= rsqrt(square);
    if (dot(direction, delta) < 0.0)
        direction = -direction;
    float3 first = piece_support(a, i, -direction);
    float3 second = piece_support(b, j, direction);
    float depth = dot(second - first, direction);
    if (depth > 0.0 && depth < distanceOut)
    {
        distanceOut = depth;
        normal = direction;
        tipA = first;
        tipB = second;
    }
}

Contact compound_contact(Body a, Body b)
{
    float limit = shape_bound(a) + shape_bound(b);
    float3 offset = a.position - b.position;
    if (dot(offset, offset) >= limit * limit)
        return (Contact)0;

    // Each body carries exactly one convex hull, so the pair needs one GJK query.
    uint i = a.meshFirst, j = b.meshFirst;
    float ra = piece_bound(a, i), rb = piece_bound(b, j);
    float3 delta = piece_center(a, i) - piece_center(b, j);
    float4x3 simplex;
    if (dot(delta, delta) >= (ra + rb) * (ra + rb) || !gjk_intersects(a, i, b, j, delta, simplex))
        return (Contact)0;

    float distanceOut = 1e10;
    float3 normal = 0.0, tipA = 0.0, tipB = 0.0;
    // GJK determines contact on the real hull. Use a bounded, sampled contact
    // normal, not an unbounded manifold solver. Collect every probe direction
    // first so the hull sample has a single call site.
    float3 probes[11];
    probes[0] = delta;
    [loop] for (uint face = 0u; face < 4u; ++face)
    {
        float3 x = simplex[(face + 1u) & 3u];
        float3 y = simplex[(face + 2u) & 3u];
        float3 z = simplex[(face + 3u) & 3u];
        probes[face + 1u] = cross(y - x, z - x);
    }
    [loop] for (uint axes = 0u; axes < 3u; ++axes)
    {
        float3 unit = axes == 0u ? float3(1, 0, 0) : axes == 1u ? float3(0, 1, 0) : float3(0, 0, 1);
        probes[5u + axes] = rotate(a.rotation, unit);
        probes[8u + axes] = rotate(b.rotation, unit);
    }
    [loop] for (uint sample = 0u; sample < 11u; ++sample)
        contact_direction(a, i, b, j, delta, probes[sample], distanceOut, normal, tipA, tipB);
    if (distanceOut >= 1e9 || !all(isfinite(normal)))
        return (Contact)0;
    float radius = max(0.001, a.mode == 2u && b.mode == 2u ? min(ra, rb) : a.mode == 2u ? rb : ra);
    float3 midpoint = 0.5 * (support_center(a, i, -normal, tipA, distanceOut)
                           + support_center(b, j, normal, tipB, distanceOut));
    Contact result = { normal, midpoint - a.position, midpoint - b.position, distanceOut / radius, radius };
    return result;
}
#endif

Contact find_contact(Body a, Body b)
{
#if !SSMT_PHYSICS_CAPSULES_ONLY
#if SSMT_PHYSICS_COMPOUND
    if (a.meshCount > 0u || b.meshCount > 0u)
        return compound_contact(a, b);
#endif
    if (a.boxHalf.x > 0.0 && b.boxHalf.x > 0.0)
        return box_contact(a, b);
    if (a.boxHalf.x > 0.0)
    {
        Contact c = capsule_box_contact(b, a);
        Contact swapped = { -c.normal, c.leverB, c.leverA, c.depth, c.radius };
        return swapped;
    }
    if (b.boxHalf.x > 0.0)
        return capsule_box_contact(a, b);
#endif
    return capsule_contact(a, b);
}

float apply_contact(inout Body a, inout Body b, float strength, float stepTime, bool block)
{
    if (!groups_allow(a, b))
        return 0.0;
    Contact c = find_contact(a, b);
    if (c.depth <= 0.0 || strength <= 0.0)
        return c.depth;
    if (c.depth >= 0.5 && !block)
    {
        a.contact = -1.0;
        b.contact = -1.0;
        return c.depth;
    }
    apply_contact_impulse(a, b, c.leverA, c.leverB, c.normal, c.depth, c.radius, strength, stepTime, block);
    return c.depth;
}


#if SSMT_PHYSICS_SELF_COLLISION
bool read_self_pair(float4 record, uint bodyCount, out uint a, out uint b)
{
    a = (uint)record.x;
    b = (uint)record.y;
    return all(isfinite(record)) && record.x >= 0.0 && record.y >= 0.0
        && record.x == (float)a && record.y == (float)b && a < b && b < bodyCount;
}

bool self_can_contact(Body a, Body b)
{
    if (a.mode != 2u || b.mode != 2u || a.radius <= 0.0 || b.radius <= 0.0)
        return false;
#if SSMT_PHYSICS_COMPOUND
    float reach = shape_bound(a) + shape_bound(b);
#else
    float reach = (a.boxHalf.x > 0.0 ? length(a.boxHalf) : a.radius + a.halfSegment)
        + (b.boxHalf.x > 0.0 ? length(b.boxHalf) : b.radius + b.halfSegment);
#endif
    float3 delta = a.position - b.position;
    return dot(delta, delta) < reach * reach;
}
#endif

bool pins_translation(float settings)
{
    return settings == 1.0 || settings <= -2.0;
}

float3 joint_response(Body child, Body parent, float3 armChild, float3 armParent, float3 impulse)
{
    return (child.inverseMass + parent.inverseMass) * impulse
        + cross(inverse_inertia(child, cross(armChild, impulse)), armChild)
        + cross(inverse_inertia(parent, cross(armParent, impulse)), armParent);
}

#if !SSMT_PHYSICS_SPRING
bool solve_joint(inout Body child, inout Body parent, inout float3 predicted, float sizeScale)
{
    float3 localChild = rotate(conjugate(child.targetRotation), child.head - child.target);
    float3 localParent = rotate(conjugate(parent.targetRotation), child.head - parent.target);
    float3 armChild = rotate(child.rotation, localChild);
    float3 armParent = rotate(parent.rotation, localParent);
    float3 gap = child.position + armChild - parent.position - armParent;
    float distance = length(gap);
    if (distance < 1e-6)
        return false;

    bool recovered = child.recoveryGap > 0.0 && distance > child.recoveryGap;
    if (recovered)
    {
        // Bound recovery at this anchor and exclude it from the next velocity update.
        float excess = min(distance - child.recoveryGap, 0.12 * sizeScale);
        float3 shift = gap * (excess / distance);
        child.position -= shift;
        predicted -= shift;
        gap -= shift;
        distance -= excess;
    }

    // An impulse along one axis can move the joint along all three. Solve the coupled response.
    float3 x = joint_response(child, parent, armChild, armParent, float3(1, 0, 0));
    float3 y = joint_response(child, parent, armChild, armParent, float3(0, 1, 0));
    float3 z = joint_response(child, parent, armChild, armParent, float3(0, 0, 1));
    float3 yz = cross(y, z), zx = cross(z, x), xy = cross(x, y);
    float determinant = dot(x, yz);
    float3 correction = gap * (min(distance, 0.06) / distance);
    float3 impulse = determinant > 1e-12
        ? float3(dot(yz, correction), dot(zx, correction), dot(xy, correction)) / determinant
        : 0.0;
    child.position -= impulse * child.inverseMass;
    parent.position += impulse * parent.inverseMass;
    child.rotation = advance_rotation(child.rotation, -inverse_inertia(child, cross(armChild, impulse)));
    parent.rotation = advance_rotation(parent.rotation, inverse_inertia(parent, cross(armParent, impulse)));
    return recovered;
}
#endif

float4 joint_goal(Body child, Body parent)
{
    return multiply(multiply(parent.rotation, conjugate(parent.targetRotation)), child.targetRotation);
}

void limit_joint_rotation(inout Body child, float4 goal)
{
    if (child.twistLimit < 0.0)
    {
        float3 error = rotation_error(child.rotation, goal);
        float angle = length(error);
        if (angle > child.angleLimit)
            child.rotation = advance_rotation(goal, error * (child.angleLimit / angle));
        return;
    }

    float3 axis = rotate(goal, child.localAxis);
    float4 delta = multiply(child.rotation, conjugate(goal));
    if (delta.w < 0.0)
        delta = -delta;
    float projection = dot(delta.xyz, axis);
    float2 pair = float2(projection, delta.w);
    float4 twist = dot(pair, pair) > 1e-12 ? normalize(float4(axis * projection, delta.w)) : float4(0, 0, 0, 1);
    float4 swing = multiply(delta, conjugate(twist));
    float3 bend = rotation_error(swing, float4(0, 0, 0, 1));
    float angle = length(bend);
    if (angle > child.angleLimit)
        swing = advance_rotation(float4(0, 0, 0, 1), bend * (child.angleLimit / angle));
    float twistAngle = 2.0 * atan2(dot(twist.xyz, axis), twist.w);
    float limited = clamp(twistAngle, -child.twistLimit, child.twistLimit);
    child.rotation = normalize(multiply(swing, advance_rotation(goal, axis * limited)));
}

#if SSMT_PHYSICS_SPRING
// Project the predicted center and spin onto rotation about one fixed pivot.
// With inertia per unit mass J, the transverse angular displacement that
// minimizes |cross(turn, arm) - travel|^2 + J * |turn - spin|^2 has this
// scalar denominator. Axial spin survives even for an off-center shape.
void solve_spring(inout Body body, float3 anchor, float4 goal, float3 baseTravel, float3 oldPosition,
                  float stepTime, float sizeScale)
{
    float4 oldRotation = body.rotation;
    float3 localArm = rotate(conjugate(body.targetRotation), body.target - body.head);
    float3 arm = rotate(oldRotation, localArm);
    float3 spin = stepTime * clamp(body.angular, -30.0, 30.0);
    float3 travel = body.position - oldPosition;
    float inertia = body.boxHalf.x > 0.0 ? dot(body.boxHalf, body.boxHalf) / 3.0
        : 0.4 * body.radius * body.radius + body.halfSegment * body.halfSegment / 3.0;
    float invPivot = rcp(max(dot(arm, arm) + inertia, 1e-8 * sizeScale * sizeScale));
    float3 turn = spin + cross(arm, travel - baseTravel - cross(spin, arm)) * invPivot;

    // Backward Euler for the restoring torque. Cap the angle, not each axis,
    // so a sudden animation jump cannot flip a short bone in a single step.
    float k = body.stiffness * stepTime * stepTime;
    turn = (turn + k * rotation_error(goal, oldRotation)) / (1.0 + k);
    float maxTurn = min(0.5, (body.linked ? 14.0 : 30.0) * stepTime);
    turn *= min(1.0, maxTurn / max(length(turn), 1e-7));
    body.rotation = advance_rotation(oldRotation, turn);
    limit_joint_rotation(body, goal);
    body.angular = rotation_error(body.rotation, oldRotation) / stepTime;
    // Retain the animated base motion but not the parent's projected correction.
    // Feeding that correction back as acceleration amplifies it down a long chain.
    float3 newArm = rotate(body.rotation, localArm);
    body.position = anchor + newArm;
    body.velocity = (baseTravel + (newArm - arm)) / stepTime;
}

// Correct the residual at the contact point, without injecting that correction
// into the velocity of this body or its children.
void project_spring_contact(inout Body body, float3 anchor, float4 goal, bool external)
{
    float depth = length(body.contactCorrection);
    if (depth < 1e-7)
        return;
    float3 normal = body.contactCorrection / depth;
    float3 arm = body.position - anchor;
    float3 axis = cross(arm + body.contactLever, normal);
    // Leave a small clearance for linked cloth pulled back toward a moving
    // support. Keep self contacts and explicit pass-through behavior unchanged.
    bool guard = external && body.linked && body.blockDeepOverlap;
    float push = guard ? 1.4 * depth : depth;
    float3 correction = axis * (push / max(dot(axis, axis), 0.1 * body.radius * body.radius));
    correction *= min(1.0, (guard ? 0.5 : 0.35) / max(length(correction), 1e-7));
    float4 oldRotation = body.rotation;
    body.rotation = advance_rotation(oldRotation, correction);
    limit_joint_rotation(body, goal);
    body.position = anchor + rotate(multiply(body.rotation, conjugate(oldRotation)), arm);
}
#else
void limit_joint_translation(inout Body child, Body parent, float3 lower, float3 upper)
{
    // A zero range on every axis means the joint is free to slide.
    if (all(abs(lower) < 1e-9) && all(abs(upper) < 1e-9))
        return;
    float3 localChild = rotate(conjugate(child.targetRotation), child.head - child.target);
    float3 localParent = rotate(conjugate(parent.targetRotation), child.head - parent.target);
    float3 gap = child.position + rotate(child.rotation, localChild)
        - parent.position - rotate(parent.rotation, localParent);
    float3 local = rotate(conjugate(parent.rotation), gap);
    float3 limited = clamp(local, lower, upper);
    if (all(abs(limited - local) < 1e-6))
        return;
    child.position += rotate(parent.rotation, limited - local);
}
#endif

void solve_soft_link(inout Body first, inout Body second, float rest, float stiffness, float interval,
                     float sizeScale, inout float lambda, float damping)
{
    float3 offset = second.position - first.position;
    float distance = length(offset);
    float inverseMass = first.inverseMass + second.inverseMass;
    if (distance < 1e-6 || inverseMass <= 0.0)
        return;
#if SSMT_PHYSICS_SPRING
    // Progressive resistance keeps a loaded skirt seam from opening while
    // preserving the authored stiffness for small deflections. Double at 5%
    // strain and bound the gain on extremely short links.
    float strain = (distance - rest) / max(rest * 0.05, 1e-6);
    // A pair of pinned arms can absorb part of the axial correction at
    // each pivot. Compensate only for links between two dynamic bodies.
    bool cloth = first.linked && second.linked;
    float k = stiffness * (cloth ? 2.0 : 1.0) * (1.0 + min(strain * strain, 50.0)) * interval * interval;
    // Implicit axial damping shares the distance, normal and mass calculation.
    float drag = damping * interval / inverseMass;
    float speed = dot(second.velocity - first.velocity, offset) / distance;
    float impulse = (k * (distance - rest) + drag * speed * interval) / (1.0 + (k + drag) * inverseMass);
#else
    float compliance = rcp(stiffness * interval * interval);
    float impulse = (distance - rest - compliance * lambda) / (inverseMass + compliance);
#endif
    float limit = 0.05 * sizeScale / max(first.inverseMass, second.inverseMass);
    impulse = clamp(impulse, -limit, limit);
    lambda += impulse;
    float3 correction = offset * (impulse / distance);
#if SSMT_PHYSICS_SPRING
    if (cloth)
    {
        // Resist shear before it opens the seam. Use the animated separation
        // as reference so a turn of the whole character does not lock the ring.
        float3 slip = (second.velocity - first.velocity) * interval;
        float3 shear = offset - (second.target - first.target);
        // Keep the extra shear response bounded on long timesteps. The
        // primary axial spring still uses the full elapsed interval.
        float gain = min(1.0, rcp(120.0 * interval));
        float dragWeight = min(0.2 * gain * gain, 4.0 * damping * interval);
        float shearWeight = min(0.02 * gain * gain, stiffness * interval * interval * inverseMass);
        correction += (dragWeight * slip + shearWeight * shear) / inverseMass;
        correction *= min(1.0, limit / max(length(correction), 1e-8));
    }
#endif
    first.position += first.inverseMass * correction;
    second.position -= second.inverseMass * correction;
}

void damp_soft_link(inout Body first, inout Body second, float damping, float interval)
{
    float3 offset = second.position - first.position;
    float distance = length(offset);
    float inverseMass = first.inverseMass + second.inverseMass;
    if (distance < 1e-6 || inverseMass <= 0.0)
        return;
    float3 axis = offset / distance;
    float speed = dot(second.velocity - first.velocity, axis);
    float3 impulse = axis * ((1.0 - exp(-damping * interval)) * speed / inverseMass);
    first.velocity += first.inverseMass * impulse;
    second.velocity -= second.inverseMass * impulse;
}

float3x4 read_skin(uint slot)
{
    uint i = slot * 12u;
    return float3x4(float4(Palette[i], Palette[i+1], Palette[i+2], Palette[i+3]),
        float4(Palette[i+4], Palette[i+5], Palette[i+6], Palette[i+7]),
        float4(Palette[i+8], Palette[i+9], Palette[i+10], Palette[i+11]));
}

void write_skin(uint slot, float3x4 rows)
{
    [unroll] for (uint row = 0; row < 3; ++row)
        [unroll] for (uint col = 0; col < 4; ++col)
            Palette[slot * 12u + row * 4u + col] = rows[row][col];
}

[numthreads(1, 1, 1)]
void main()
{
    uint objectRows, bodyRows, followerCount, paletteRows;
    ObjectCB.GetDimensions(objectRows);
    Capsules.GetDimensions(bodyRows);
    Followers.GetDimensions(followerCount);
    Palette.GetDimensions(paletteRows);
    uint count = bodyRows / 5u;
    float4 control = IniParams[46]; // time, frame, reset generation, gravity multiplier
    bool enabled = IniParams[47].y > 0.0;
    bool canAdvance = IniParams[47].z >= 0.0;
    if (objectRows < 4 || count == 0 || count > MaxBodies)
        return;
    uint airRows = 0;
    bool readJoints = IniParams[47].w == JointParamsTag;
    if (readJoints || IniParams[47].w == AirParamsTag)
        AirDrag.GetDimensions(airRows);
    bool hasAirProfile = airRows == count;
    uint jointRows = 0, linkCount = 0, jointStride = 1u, linkStart = 0u;
#if SSMT_PHYSICS_SELF_COLLISION
    uint selfStart = 0u, selfPairs = 0u;
#endif
#if SSMT_PHYSICS_COMPOUND
    uint compoundTable = 0u;
#endif
    if (readJoints)
    {
        JointOptions.GetDimensions(jointRows);
        float4 layout = jointRows > 0u ? JointOptions[0] : 0.0;
        jointStride = layout.z == 6.0 ? 6u : 4u;
        linkStart = 2u + count * jointStride;
        if (jointRows < linkStart || layout.x != count)
            readJoints = false;
        else
        {
            linkCount = min(min((uint)layout.y, MaxSoftLinks), (jointRows - linkStart) / 2u);
#if SSMT_PHYSICS_COMPOUND
            uint table = (uint)layout.w;
            if (table >= linkStart + linkCount * 2u && table + count * 3u <= jointRows)
                compoundTable = table;
#endif
        }
    }
#if SSMT_PHYSICS_COMPOUND
    if (compoundTable == 0u)
        return;
#endif
#if SSMT_PHYSICS_SELF_COLLISION
    if (readJoints && jointRows > 1u)
    {
        float4 end = JointOptions[jointRows - 1u];
        if (all(isfinite(end)) && end.x == 27161.0 && end.w == 37161.0 && end.z >= 1.0 && end.z <= 120.0
            && end.y >= (float)(linkStart + 2u * linkCount) && end.y + end.z == (float)(jointRows - 1u))
        {
            selfStart = (uint)end.y;
            selfPairs = (uint)end.z;
        }
    }
#endif
    float4x4 world = transpose(float4x4(ObjectCB[0], ObjectCB[1], ObjectCB[2], ObjectCB[3]));
    if (!all(isfinite(world[3])) || any(abs(world[3] - float4(0,0,0,1)) > 1e-4))
        return;
    float3 x = ObjectCB[0].xyz, y = ObjectCB[1].xyz, z = ObjectCB[2].xyz;
    float determinant = dot(x, cross(y, z));
    if (!isfinite(determinant) || abs(determinant) < 1e-6)
        return;
    float3x3 inverseWorld = float3x3(cross(y,z), cross(z,x), cross(x,y)) / determinant;
    float3 origin = ObjectCB[3].xyz;
    if (!all(isfinite(origin)))
        return;
    float4 stamp = State[0];
    bool reset = stamp.y == 0.0 || stamp.z != control.z || State[1].w != (enabled ? 1.0 : 0.0);
    if (!canAdvance && (reset || !enabled))
        return;
    bool advance = canAdvance && (reset || stamp.y != control.y + 1.0);
    bool rebase = advance && !reset && (control.x < stamp.x
        || control.x - stamp.x > 0.15 || length(State[1].xyz - origin) > 1.25);
#if SSMT_PHYSICS_BODIES <= 32 && !SSMT_PHYSICS_COMPOUND
    Body bodies[MaxBodies];
#endif
    uint colliderIndices[MaxBodies], dynamicIndices[MaxBodies];
    uint colliderCount = 0u, dynamicCount = 0u;
    float3 previousP[MaxBodies];
    float4 previousQ[MaxBodies];
    // Keep per-actor read-only data out of Body so both 128-actor variants
    // fit the cs_5_0 limit of 32 KiB of groupshared memory.
    float2 dampingReference[MaxBodies];
#if !SSMT_PHYSICS_SPRING
    float3 linearLower[MaxBodies], linearUpper[MaxBodies];
#endif
    float sizeScale = pow(abs(determinant), 1.0 / 3.0);
    uint historyStart = 2 + count * ActorRows;
    uint offsetStart = historyStart + max(count * count, 1u + 2u * count);
    uint motionStateRow = offsetStart + count;
    uint stateRows;
    State.GetDimensions(stateRows);
    bool hasTargets = stateRows >= historyStart + 1u + 2u * count;
#if SSMT_PHYSICS_SPRING
    if (!hasTargets || !readJoints || JointOptions[1].x != 27151.0)
        return;
#endif
    bool hasMotionState = motionStateRow < stateRows;
#if SSMT_PHYSICS_SELF_COLLISION
    // Reuse the unused part of the former pair table, or the appended rows
    // on small rigs. Older short buffers retain the point-speed test.
    uint restStart = historyStart + 1u + 2u * count;
    if (restStart + 2u * count > offsetStart)
        restStart = motionStateRow + 2u;
    bool trackRestPose = selfPairs > 0u && restStart + 2u * count <= stateRows;
#endif
    // Treat the rig as a single island: joints, soft links and self pairs may
    // all transfer motion. Keep the sleep clock in unused angular state lanes.
    const float sleepDelay = 0.5;
    float strength = max(0.0, IniParams[47].x);
    bool unchanged = advance && enabled && !reset && !rebase && hasTargets
        && motionStateRow + 1u < stateRows && strength > 0.0;
    if (unchanged)
        unchanged = all(State[motionStateRow+1u].zw == float2(control.w, strength));
    float restTime = sleepDelay;
    float maxLag = 0.85 * max(1.0, sizeScale);
    uint limitedCount = 0;
    uint motionReference = count;
    uint rootReference = 0u;
    [loop] for (uint i = 0; i < count; ++i)
    {
        uint p = i * 5u;
        float4 spec = Capsules[p];
        uint slot = (uint)spec.x;
        if ((slot + 1u) * 12u > paletteRows)
            return;
        float3x4 skin = read_skin(slot);
        float4x4 pose = mul(world, float4x4(skin[0], skin[1], skin[2], float4(0,0,0,1)));
        float3 bx = float3(pose[0].x, pose[1].x, pose[2].x);
        float3 by = float3(pose[0].y, pose[1].y, pose[2].y);
        if (!all(isfinite(bx)) || !all(isfinite(by)) || length(cross(bx, by)) < 1e-6)
            return;
        Body body = (Body)0;
        body.targetRotation = basis_rotation(bx, by);
        body.target = mul(pose, float4(Capsules[p+1u].xyz, 1)).xyz;
        body.head = mul(pose, float4(Capsules[p+3u].xyz, 1)).xyz;
        if (!all(isfinite(body.target)) || !all(isfinite(body.head)))
            return;
        body.localAxis = rotate(conjugate(body.targetRotation),
            normalize(mul((float3x3)pose, Capsules[p+2u].xyz)));
        body.mode = (uint)spec.z;
        body.parent = (int)spec.y;
        if (body.parent < 0)
        {
            if (motionReference == count && body.mode != 2)
                motionReference = i;
            rootReference = i;
        }
        body.radius = Capsules[p+1u].w * sizeScale;
        body.halfSegment = Capsules[p+2u].w * sizeScale;
        body.angleLimit = Capsules[p+3u].w;
        uint jointRow = 2u + i * jointStride;
        float4 joint = readJoints ? JointOptions[jointRow] : float4(-1, 0, 0, 0);
        body.twistLimit = joint.x;
#if !SSMT_PHYSICS_SPRING
        body.recoveryGap = joint.y * sizeScale;
        linearLower[i] = readJoints ? JointOptions[jointRow + 2u].xyz * sizeScale : 0.0;
        linearUpper[i] = readJoints ? JointOptions[jointRow + 3u].xyz * sizeScale : 0.0;
#else
        body.linked = JointOptions[jointRow + 3u].w > 0.0;
#endif
        body.blockDeepOverlap = joint.z > 0.0 && body.mode == 2;
        body.groupLayers = readJoints ? (uint)clamp(joint.w, 0.0, 65535.0) : 1u;
        body.collisionLayers = 0xFFFFu;
        body.damping = Capsules[p+4u].x;
        body.stiffness = Capsules[p+4u].y;
        // Without a joint row the two friction coefficients collapse onto the packed one.
        body.staticFriction = Capsules[p+4u].z;
        body.dynamicFriction = Capsules[p+4u].z;
        body.restitution = 0.0;
        if (readJoints)
        {
            float4 surface = JointOptions[jointRow + 1u];
            body.staticFriction = surface.x;
            body.dynamicFriction = surface.y;
            body.restitution = clamp(surface.z, 0.0, 1.0);
            body.collisionLayers = (uint)clamp(surface.w, 0.0, 65535.0);
        }
#if !SSMT_PHYSICS_CAPSULES_ONLY
        if (readJoints && jointStride == 6u && body.mode != 0)
        {
            float4 box = JointOptions[jointRow + 4u];
            body.boxHalf = box.xyz * sizeScale;
            body.boxCorner = box.w * sizeScale;
            body.boxSide = JointOptions[jointRow + 5u].xyz;
        }
#endif
        body.airDrag = hasAirProfile ? AirDrag[i] : 0.0;
        float settings = abs(Capsules[p+4u].w);
        body.gravityScale = settings >= 2.0 ? settings - 2.0 : 1.0;
#if SSMT_PHYSICS_COMPOUND
        uint meshRecord = compoundTable + i * 3u;
        if (compoundTable > 0u && body.mode != 0u)
        {
            float4 compound = JointOptions[meshRecord];
            if (!all(isfinite(compound)) || compound.x < 0.0 || compound.y < 0.0 || compound.y > 8.0
                || !valid_compound((uint)compound.x, (uint)compound.y, compoundTable + count * 3u, jointRows))
                return;
            body.meshFirst = (uint)compound.x;
            body.meshCount = (uint)compound.y;
            body.meshScale = sizeScale;
        }
#endif
        if (body.mode == 2)
        {
            body.inverseMass = rcp(spec.w);
#if SSMT_PHYSICS_COMPOUND
            if (body.meshCount > 0u)
            {
                float factor = rcp(spec.w * sizeScale * sizeScale);
                body.inverseInertia = JointOptions[meshRecord + 1u].xyz * factor;
                body.inertiaCross = JointOptions[meshRecord + 2u].xyz * factor;
            }
            else
#endif
            if (body.boxHalf.x > 0.0)
            {
                float3 squared = body.boxHalf * body.boxHalf;
                body.inverseInertia = rcp(max(spec.w / 3.0 * (squared.yzx + squared.zxy), 1e-8));
            }
            else
                body.inverseInertia = float3(capsule_inverse_inertia(spec.w, body.radius, body.halfSegment), 0.0);
        }
        uint state = 2u + ActorRows * i;
        body.position = reset ? body.target : State[state].xyz;
        body.rotation = reset ? body.targetRotation : State[state+1u];
        body.velocity = reset ? 0 : State[state+2u].xyz;
        float4 angularState = reset ? 0.0 : State[state+3u];
        body.angular = angularState.xyz;
        if (unchanged)
        {
            uint targetRow = historyStart + 1u + 2u * i;
            unchanged = all(State[targetRow] == float4(body.target, 1.0))
                && all(State[targetRow+1u] == body.targetRotation)
                && State[state+2u].w == body.radius;
            restTime = min(restTime, angularState.w);
        }
        body.contact = reset ? 0 : State[state].w;
        body.contactForce = reset ? 0 : State[state+5u].xyz;
        if (rebase)
        {
            uint previousTarget = historyStart + 1u + 2u * i;
            if (hasTargets && State[previousTarget].w == 1.0)
            {
                float4 turn = multiply(body.targetRotation, conjugate(State[previousTarget+1u]));
                body.position = body.target + rotate(turn, body.position - State[previousTarget].xyz);
                body.rotation = multiply(turn, body.rotation);
            }
            else
                body.position += origin - State[1].xyz;
            body.velocity = 0.0;
            body.angular = 0.0;
        }
        if (!all(isfinite(body.position)))
            body.position = body.target;
        if (!all(isfinite(body.rotation)) || dot(body.rotation, body.rotation) < 1e-6)
            body.rotation = body.targetRotation;
        if (!all(isfinite(body.velocity))) body.velocity = 0.0;
        if (!all(isfinite(body.angular))) body.angular = 0.0;
#if !SSMT_PHYSICS_SPRING
        if (advance && body.mode == 2)
        {
            float3 lag = body.position - body.target;
            float distance = length(lag);
            if (distance > maxLag)
            {
                // Recover a single translated capsule without resetting the group's rotations.
                body.position = body.target + lag * (maxLag / distance);
                float3 outward = lag / distance;
                body.velocity -= outward * max(0.0, dot(body.velocity, outward));
                ++limitedCount;
            }
        }
#endif
        bodies[i] = body;
        if (advance && body.radius > 0.0)
        {
            if (body.mode == 2)
                dynamicIndices[dynamicCount++] = i;
            else
                colliderIndices[colliderCount++] = i;
        }
        previousP[i] = body.position;
        previousQ[i] = body.rotation;
#if SSMT_PHYSICS_SPRING
        // Dynamic actors need the previous animated pivot, not the collider
        // interpolation data. Reconstruct it once per frame for all substeps.
        if (advance && body.mode == 2)
        {
            uint row = historyStart + 1u + 2u * i;
            previousQ[i] = State[row+1u];
            previousP[i] = State[row].xyz + rotate(multiply(previousQ[i], conjugate(body.targetRotation)),
                body.head - body.target);
        }
#endif
        dampingReference[i] = 0.0;
    }

    if (advance)
    {
        float4 settings = IniParams[48];
        if (settings.w != SolverParamsTag)
            settings.xyz = float3(120.0, 4.0, 4.0);
        float elapsed = reset || rebase || !enabled ? 0.0 : max(control.x - stamp.x, 0.0);
        uint refIndex = motionReference < count ? motionReference : rootReference;
        uint lastTarget = historyStart + 1u + 2u * refIndex;
        bool hasPreviousTarget = elapsed > 0.0 && hasTargets && State[lastTarget].w == 1.0;
        float3 targetDelta = 0.0;
        if (hasPreviousTarget)
        {
            targetDelta = bodies[refIndex].target - State[lastTarget].xyz;
            // Dampen motion relative to the moving character. Air drag is applied separately.
            float horizontalSpeed = length(targetDelta.xz) / elapsed;
            if (horizontalSpeed > (hasAirProfile ? 1e-5 : 2.0 * sizeScale))
            {
                float2 direction = normalize(targetDelta.xz);
                [loop] for (uint i = 0; i < count; ++i)
                {
                    uint previous = historyStart + 1u + 2u * i;
                    if (bodies[i].mode != 2 || State[previous].w != 1.0)
                        continue;
                    // Isolated animation of a collider must not transport other bodies.
                    float2 delta = bodies[i].target.xz - State[previous].xz;
                    float speedAlongMotion = clamp(dot(delta, direction) / elapsed, 0.0, horizontalSpeed);
                    float blend = hasAirProfile ? 1.0 : smoothstep(2.0 * sizeScale, 3.5 * sizeScale, speedAlongMotion);
                    dampingReference[i] = direction * (speedAlongMotion * blend);
                }
            }
        }
        bool moving = false;
        float quietTime = 0.0;
        float speed = 0.0, turnSpeed = 0.0;
        if (settings.x < 0.0 && hasMotionState && hasTargets && !reset)
        {
            float4 previousMotion = State[motionStateRow];
            moving = previousMotion.x > 0.5;
            if (hasPreviousTarget)
            {
                speed = length(targetDelta) / elapsed;
                turnSpeed = length(rotation_error(bodies[refIndex].targetRotation, State[lastTarget+1u])) / elapsed;
                if (speed >= 0.55 || turnSpeed >= 1.2)
                    moving = true;
                else if (moving && speed < 0.22 && turnSpeed < 0.35)
                {
                    quietTime = previousMotion.y + elapsed;
                    moving = quietTime < 0.20;
                }
            }
        }
        bool useSubsteps = settings.x != 0.0 && !moving;
        if (hasMotionState)
            State[motionStateRow] = float4(moving ? 1.0 : 0.0, quietTime, speed, turnSpeed);
        // Fixed-per-frame mode stores its step count as a negative budget.
        uint frameSteps = (uint)clamp(-settings.y, 1.0, 8.0);
        float stepTime = elapsed / frameSteps;
        uint steps = elapsed > 0.0 ? frameSteps : 0u;
        float remainder = 0.0;
        if (useSubsteps)
        {
            stepTime = rcp(clamp(abs(settings.x), 60.0, 360.0));
            uint maxSubsteps = (uint)clamp(settings.y, 2.0, 16.0);
#if SSMT_PHYSICS_SPRING
            // Consume the same duration as the animated anchor. A fixed clock
            // alternates between zero and one step above the nominal frequency.
            steps = elapsed > 0.0 ? (uint)clamp(floor(elapsed / stepTime + 0.5), 1.0, (float)maxSubsteps) : 0u;
            stepTime = min(elapsed, maxSubsteps * stepTime) / max(steps, 1u);
#else
            float amount = reset || rebase || !enabled ? 0.0
                : min(stamp.w + elapsed, stepTime * maxSubsteps);
            steps = min(maxSubsteps, (uint)floor(amount / stepTime + 1e-4));
            remainder = max(0.0, amount - steps * stepTime);
#endif
        }
#if SSMT_PHYSICS_SPRING
        const bool jointsPerFrame = false;
        const uint iterations = 1u;
#else
        bool jointsPerFrame = settings.z < 0.0;
        uint iterations = (uint)clamp(abs(settings.z), 1.0, 12.0);
#endif
        uint jointPasses = 0u;
        uint recoveries = 0u;
        if (!unchanged || limitedCount > 0u)
            restTime = 0.0;
        if (restTime >= sleepDelay)
            steps = 0u;
        [loop] for (uint step = 0; step < steps; ++step)
        {
            float3 stepP[MaxBodies];
            float4 stepQ[MaxBodies];
#if SSMT_PHYSICS_SPRING
            float3 extents[MaxBodies];
#endif
            [loop] for (uint i = 0; i < count; ++i)
            {
                Body body = bodies[i];
                stepP[i] = body.position;
                stepQ[i] = body.rotation;
                body.contact = 0.0;
                body.contactForce = 0.0;
                body.contactCorrection = 0.0;
                if (body.mode != 2)
                {
                    float fraction = (float)(step + 1u) / steps;
                    body.position = lerp(previousP[i], body.target, fraction);
                    body.rotation = advance_rotation(previousQ[i],
                        fraction * rotation_error(body.targetRotation, previousQ[i]));
                    body.velocity = (body.position - stepP[i]) / stepTime;
                    body.angular = rotation_error(body.rotation, stepQ[i]) / stepTime;
                }
                else
                {
                    float decay = exp(-body.damping * stepTime);
                    float3 reference = float3(dampingReference[i].x, 0.0, dampingReference[i].y);
#if SSMT_PHYSICS_SPRING
                    if (body.linked)
                    {
                        // Limit lag relative to the animated pivot. An abrupt stop
                        // must not inject the full running speed into every link.
                        float3 baseVelocity = (body.head - previousP[i]) / (stepTime * steps);
                        float3 lag = body.velocity - baseVelocity;
                        body.velocity = baseVelocity + lag * min(1.0, 0.7 * sizeScale / max(length(lag), 1e-7));
                    }
#endif
                    body.velocity = reference + (body.velocity - reference) * decay
                        + float3(0, -9.81 * control.w * body.gravityScale * stepTime, 0);
                    // Integrate quadratic drag without reversing the velocity on long steps.
                    body.velocity.xz /= 1.0 + body.airDrag * length(body.velocity.xz) * stepTime;
#if SSMT_PHYSICS_SPRING
                    body.angular *= decay;
                    body.position += stepTime * clamp(body.velocity, -12.0, 12.0);
#else
                    float4 targetRotation = body.targetRotation;
                    if (body.parent >= 0)
                        targetRotation = joint_goal(body, bodies[body.parent]);
                    body.angular = body.angular * decay + rotation_error(targetRotation, body.rotation)
                        * (body.stiffness * stepTime);
#endif
                }
#if SSMT_PHYSICS_SPRING
#if !SSMT_PHYSICS_SELF_COLLISION
                if (body.mode != 2)
#endif
                    extents[i] = contact_extent(body);
#endif
                bodies[i] = body;
            }
#if !SSMT_PHYSICS_SPRING
#if SSMT_PHYSICS_SELF_COLLISION
            // One extra group consumes only the explicit unordered body pairs.
            // Both normal/simulated contacts share the same one-thread solver.
            [loop] for (uint owner = 0; owner < count + (selfPairs > 0u ? 1u : 0u); ++owner)
            {
                const bool selfPass = owner == count;
                const uint safeOwner = min(owner, count - 1u);
                if (strength <= 0.0 || (!selfPass && bodies[safeOwner].radius <= 0.0))
                    continue;
                bool dynamic = !selfPass && bodies[safeOwner].mode == 2;
                uint partners = selfPass ? selfPairs : dynamic ? colliderCount : dynamicCount;
                [loop] for (uint partner = 0u; partner < partners; ++partner)
                {
                    uint a = owner;
                    uint b;
                    bool block;
                    if (selfPass)
                    {
                        float4 pair = JointOptions[selfStart + partner];
                        if (!read_self_pair(pair, count, a, b))
                            continue;
                        block = pair.z != 1.0;
                    }
                    else
                    {
                        b = dynamic ? colliderIndices[partner] : dynamicIndices[partner];
                        if (b <= a)
                            continue;
                        block = bodies[a].blockDeepOverlap || bodies[b].blockDeepOverlap;
                    }
                    Body first = bodies[a], second = bodies[b];
                    if (selfPass && !self_can_contact(first, second))
                        continue;
#else
            [loop] for (uint a = 0; a < count; ++a)
            {
                if (strength <= 0.0 || bodies[a].radius <= 0.0)
                    continue;
                bool dynamic = bodies[a].mode == 2;
                uint partners = dynamic ? colliderCount : dynamicCount;
                [loop] for (uint partner = 0u; partner < partners; ++partner)
                {
                    uint b = dynamic ? colliderIndices[partner] : dynamicIndices[partner];
                    if (b <= a)
                        continue;
                    Body first = bodies[a], second = bodies[b];
                    bool block = first.blockDeepOverlap || second.blockDeepOverlap;
#endif
                    apply_contact(first, second, strength, stepTime, block);
                    bodies[a] = first;
                    bodies[b] = second;
                }
            }
            [loop] for (uint actor = 0; actor < count; ++actor)
            {
                if (bodies[actor].mode == 2)
                {
                    float3 correction = bodies[actor].contactCorrection;
                    float distance = length(correction);
                    float limit = 0.04 * sizeScale;
                    correction *= distance > limit ? limit / distance : 1.0;
                    bodies[actor].position += correction;
                    stepP[actor] += correction;
                    bodies[actor].position += stepTime * clamp(bodies[actor].velocity, -12.0, 12.0);
                    bodies[actor].rotation = advance_rotation(bodies[actor].rotation,
                        stepTime * clamp(bodies[actor].angular, -30.0, 30.0));
                }
            }
#endif
            bool solveAtFrameEnd = jointsPerFrame && step + 1u == steps;
            if (solveAtFrameEnd)
            {
                [loop] for (uint i = 0; i < count; ++i)
                {
                    stepP[i] = bodies[i].position;
                    stepQ[i] = bodies[i].rotation;
                }
            }
            uint passes = !jointsPerFrame || solveAtFrameEnd ? iterations : 0u;
            jointPasses += passes;
            float interval = solveAtFrameEnd ? stepTime * steps : stepTime;
#if !SSMT_PHYSICS_SPRING
            float multipliers[MaxSoftLinks];
            [loop] for (uint link = 0; link < linkCount; ++link)
                multipliers[link] = 0.0;
#endif
            [loop] for (uint iteration = 0; iteration < passes; ++iteration)
            {
#if !SSMT_PHYSICS_SPRING
                [loop] for (uint i = 0; i < count; ++i)
                {
                    Body body = bodies[i];
                    if (body.mode != 2 || body.parent < 0)
                        continue;
                    Body parent = bodies[body.parent];
                    limit_joint_rotation(body, joint_goal(body, parent));
                    limit_joint_translation(body, parent, linearLower[i], linearUpper[i]);
                    float3 predicted = stepP[i];
                    if (solve_joint(body, parent, predicted, sizeScale))
                        ++recoveries;
                    stepP[i] = predicted;
                    bodies[i] = body;
                    bodies[body.parent] = parent;
                }
#endif
                [loop] for (uint link = 0; link < linkCount; ++link)
                {
                    float4 spec = JointOptions[linkStart + link * 2u];
                    uint a = (uint)spec.x, b = (uint)spec.y;
                    if (a >= count || b >= count || a == b || spec.w <= 0.0)
                        continue;
                    Body first = bodies[a], second = bodies[b];
#if SSMT_PHYSICS_SPRING
                    float multiplier = 0.0;
                    float4 options = JointOptions[linkStart + link * 2u + 1u];
                    solve_soft_link(first, second, spec.z * sizeScale, spec.w, interval, sizeScale, multiplier, options.x);
                    // A matching link one row above shares a fraction of the
                    // load. No additional constraint pass or ancestor traversal.
                    uint2 parent = (uint2)options.yz - 1u;
                    if (all(parent < count))
                    {
                        bodies[parent.x].position += 0.1 * (first.position - bodies[a].position);
                        bodies[parent.y].position += 0.1 * (second.position - bodies[b].position);
                    }
#else
                    float multiplier = multipliers[link];
                    solve_soft_link(first, second, spec.z * sizeScale, spec.w, interval, sizeScale, multiplier, 0.0);
                    multipliers[link] = multiplier;
#endif
                    bodies[a].position = first.position;
                    bodies[b].position = second.position;
                }
            }
            bool supported = false;
            bool quiet = unchanged;
#if SSMT_PHYSICS_SPRING
            // Handle the optional self pairs on predicted poses first. Then, in
            // parent order, resolve each pivot and test its new pose against the
            // animated colliders. Children see the corrected parent immediately.
            [loop] for (uint index = 0u; index <= count; ++index)
            {
                bool selfPass = index == 0u;
                uint actorIndex = 0u;
                uint partners = colliderCount;
                float3 anchor = 0.0;
                float4 goal = 0.0;
                Body body = (Body)0;
                if (selfPass)
                {
#if SSMT_PHYSICS_SELF_COLLISION
                    partners = selfPairs;
#else
                    continue;
#endif
                }
                else
                {
                    actorIndex = (uint)JointOptions[4u + (index - 1u) * jointStride].w;
                    if (actorIndex >= count)
                        return;
                    body = bodies[actorIndex];
                    if (body.mode != 2)
                        continue;
                    anchor = body.head;
                    goal = body.targetRotation;
                    float4 previous = previousQ[actorIndex];
                    float3 previousHead = previousP[actorIndex];
                    float3 baseTravel = (body.head - previousHead) / steps;
                    if (body.parent >= 0)
                    {
                        Body parent = bodies[body.parent];
                        float4 swing = multiply(parent.rotation, conjugate(parent.targetRotation));
                        anchor = parent.position + rotate(swing, body.head - parent.target);
                        goal = multiply(swing, goal);
                    }
                    else if (step + 1u < steps && hasTargets)
                    {
                        // A standalone spring is attached to its own animated head.
                        float fraction = (float)(step + 1u) / steps;
                        goal = advance_rotation(previous, fraction * rotation_error(goal, previous));
                        anchor = lerp(previousHead, body.head, fraction);
                    }
                    solve_spring(body, anchor, goal, baseTravel, stepP[actorIndex], stepTime, sizeScale);
#if SSMT_PHYSICS_SELF_COLLISION
                    project_spring_contact(body, anchor, goal, false);
                    body.contactCorrection = 0.0;
#endif
                    extents[actorIndex] = contact_extent(body);
                }
                [loop] for (uint partner = 0u; partner < partners && strength > 0.0; ++partner)
                {
                    uint a = actorIndex, b;
                    bool block;
#if SSMT_PHYSICS_SELF_COLLISION
                    if (selfPass)
                    {
                        float4 pair = JointOptions[selfStart + partner];
                        if (!read_self_pair(pair, count, a, b))
                            continue;
                        body = bodies[a];
                        block = pair.z != 1.0;
                    }
                    else
#endif
                    {
                        b = colliderIndices[partner];
                        block = body.blockDeepOverlap;
                    }
                    if (any(abs(body.position - bodies[b].position) > extents[a] + extents[b]))
                        continue;
                    Body second = bodies[b];
                    apply_contact(body, second, strength, stepTime, block);
#if SSMT_PHYSICS_SELF_COLLISION
                    if (selfPass)
                    {
                        bodies[a] = body;
                        bodies[b] = second;
                        continue;
                    }
#endif
                    // Kinematic colliders only receive contact diagnostics.
                    bodies[b].contact = second.contact;
                    bodies[b].contactForce = second.contactForce;
                }
                if (!selfPass)
                {
                    project_spring_contact(body, anchor, goal, true);
                    bodies[actorIndex].position = body.position;
                    bodies[actorIndex].rotation = body.rotation;
                    bodies[actorIndex].velocity = body.velocity;
                    bodies[actorIndex].angular = body.angular;
                    bodies[actorIndex].contact = body.contact;
                    bodies[actorIndex].contactForce = body.contactForce;
                }
            }
#endif
            [loop] for (uint actorIndex = 0; actorIndex < count; ++actorIndex)
            {
                if (bodies[actorIndex].mode == 2)
                {
                    Body body = bodies[actorIndex];
#if !SSMT_PHYSICS_SPRING
                    if (passes > 0u && body.parent >= 0 && body.twistLimit >= 0.0)
                        limit_joint_rotation(body, joint_goal(body, bodies[body.parent]));
                    if (body.parent >= 0)
                        limit_joint_translation(body, bodies[body.parent], linearLower[actorIndex], linearUpper[actorIndex]);
                    if (solveAtFrameEnd)
                    {
                        // Apply the correction over the full interval since the previous joint solve.
                        float inverseFrameTime = rcp(stepTime * steps);
                        body.velocity = clamp(body.velocity, -12.0, 12.0)
                            + (body.position - stepP[actorIndex]) * inverseFrameTime;
                        body.angular = clamp(body.angular, -30.0, 30.0)
                            + rotation_error(body.rotation, stepQ[actorIndex]) * inverseFrameTime;
                    }
                    else
                    {
                        body.velocity = (body.position - stepP[actorIndex]) / stepTime;
                        body.angular = rotation_error(body.rotation, stepQ[actorIndex]) / stepTime;
                    }
#endif
                    // A free drifting root must stay awake.
                    float reach = body.boxHalf.x > 0.0 ? length(body.boxHalf) : body.radius + body.halfSegment;
                    float spin = length(body.angular);
                    float pointSpeed = length(body.velocity) + spin * reach;
                    supported = supported || body.contact > 0.0;
                    quiet = quiet && (body.parent >= 0 || body.contact > 0.0 || pointSpeed < 1e-5 * sizeScale);
#if SSMT_PHYSICS_SELF_COLLISION
                    if (trackRestPose)
                    {
                        // Opposing contacts can reverse velocity every step without
                        // moving far. Bound the excursion of every point over the
                        // entire quiet interval, including rotation about the center.
                        uint refRow = restStart + 2u * actorIndex;
                        if (restTime == 0.0)
                        {
                            State[refRow] = float4(body.position, 0.0);
                            State[refRow+1u] = body.rotation;
                        }
                        else
                        {
                            float4 turn = multiply(body.rotation, conjugate(State[refRow+1u]));
                            float chord = 2.0 * length(turn.xyz);
                            float travel = distance(body.position, State[refRow].xyz) + chord * reach;
                            quiet = quiet && travel < 0.002 * sizeScale && chord < 0.1;
                        }
                    }
                    else
#endif
                        quiet = quiet && pointSpeed < 0.025 * sizeScale && spin < 0.75;
#if !SSMT_PHYSICS_SPRING
                    bodies[actorIndex] = body;
#endif
                }
            }
            if (passes > 0u)
            {
                restTime = quiet && supported && recoveries == 0u ? min(sleepDelay, restTime + interval) : 0.0;
#if !SSMT_PHYSICS_SPRING
                [loop] for (uint link = 0; link < linkCount; ++link)
                {
                    uint row = linkStart + link * 2u;
                    float4 spec = JointOptions[row];
                    uint a = (uint)spec.x, b = (uint)spec.y;
                    if (a >= count || b >= count || a == b)
                        continue;
                    Body first = bodies[a], second = bodies[b];
                    damp_soft_link(first, second, JointOptions[row+1u].x, interval);
                    bodies[a] = first;
                    bodies[b] = second;
                }
#endif
            }
        }
        [loop] for (uint i = 0; i < count; ++i)
        {
            uint state = 2u + ActorRows * i;
            Body body = bodies[i];
            State[state] = float4(body.position, body.contact);
            State[state+1u] = body.rotation;
            State[state+2u] = float4(restTime >= sleepDelay ? 0.0 : body.velocity, body.radius);
            State[state+3u] = float4(restTime >= sleepDelay ? 0.0 : body.angular, restTime);
            State[state+4u] = float4(axis_of(body), body.halfSegment);
            State[state+5u] = float4(body.contactForce, 0.0);
            if (hasTargets)
            {
                uint target = historyStart + 1u + 2u * i;
                State[target] = float4(body.target, 1.0);
                State[target+1u] = body.targetRotation;
            }
        }
        if (hasTargets)
            State[historyStart] = float4(reset ? 1.0 : 0.0, rebase ? 1.0 : 0.0, limitedCount, steps);
        if (motionStateRow + 1u < stateRows)
            State[motionStateRow+1u] = float4(jointPasses, recoveries, control.w, strength);
        State[0] = float4(control.x, control.y + 1.0, control.z, remainder);
        State[1] = float4(origin, enabled ? 1.0 : 0.0);
    }
    if (!enabled)
        return;
#if !SSMT_PHYSICS_SPRING
    float3 shoulderOffsets[MaxBodies];
    [loop] for (uint i = 0u; i < count; ++i)
    {
        shoulderOffsets[i] = 0.0;
        Body root = bodies[i];
        if (!pins_translation(Capsules[i * 5u + 4u].w) || root.mode != 2 || root.parent >= (int)count)
            continue;
        float3 anchor = root.head;
        if (root.parent >= 0)
        {
            if (bodies[root.parent].mode == 2)
                continue;
            uint parentSlot = (uint)Capsules[(uint)root.parent * 5u].x;
            float3x4 parentSkin = read_skin(parentSlot);
            float3 bindHead = Capsules[i * 5u + 3u].xyz;
            anchor = mul(world, float4(mul(parentSkin, float4(bindHead, 1.0)), 1.0)).xyz;
        }
        uint savedRoot = 2u + ActorRows * i;
        float4 rootSwing = multiply(State[savedRoot+1u], conjugate(root.targetRotation));
        float3 currentHead = State[savedRoot].xyz + rotate(rootSwing, root.head - root.target);
        if (all(isfinite(currentHead)) && all(isfinite(anchor)))
            shoulderOffsets[i] = anchor - currentHead;
    }

    float3 renderOffsets[MaxBodies];
    [loop] for (uint actor = 0u; actor < count; ++actor)
    {
        float3 offset = 0.0;
        int ancestor = (int)actor;
        [loop] for (uint depth = 0u; depth < count && ancestor >= 0 && ancestor < (int)count; ++depth)
        {
            if (pins_translation(Capsules[(uint)ancestor * 5u + 4u].w))
            {
                offset = shoulderOffsets[ancestor];
                break;
            }
            ancestor = bodies[ancestor].parent;
        }
        renderOffsets[actor] = offset;
        if (offsetStart + actor < stateRows)
            State[offsetStart+actor] = float4(offset, 0.0);
    }
#endif

    [loop] for (uint slot = 0; slot < min(followerCount, paletteRows / 12u); ++slot)
    {
        int index = Followers[slot];
        if (index < 0)
            continue;
        Body body = bodies[index];
        uint saved = 2u + ActorRows * (uint)index;
        if (!all(isfinite(State[saved])) || !all(isfinite(State[saved+1u])))
            continue;
#if SSMT_PHYSICS_SPRING
        float3 center = State[saved].xyz;
#else
        float3 center = State[saved].xyz + renderOffsets[index];
        float3 lag = center - body.target;
        float distance = length(lag);
        if (distance > maxLag)
            center = body.target + lag * (maxLag / distance);
#endif
        float4 swing = multiply(State[saved+1u], conjugate(body.targetRotation));
        float3x4 skin = read_skin(slot);
        float4x4 before = mul(world, float4x4(skin[0], skin[1], skin[2], float4(0,0,0,1)));
        float3x4 after;
        [unroll] for (uint col = 0; col < 4; ++col)
        {
            float3 value = float3(before[0][col], before[1][col], before[2][col]);
            if (col == 3)
                value = rotate(swing, value - body.target) + center - origin;
            else
                value = rotate(swing, value);
            value = mul(inverseWorld, value);
            after[0][col] = value.x;
            after[1][col] = value.y;
            after[2][col] = value.z;
        }
        write_skin(slot, after);
    }
}
    uint groupStart = 0u;
