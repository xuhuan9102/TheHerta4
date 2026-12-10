Texture1D<float4> IniParams : register(t120);
StructuredBuffer<uint4> Faces : register(t108);
Buffer<uint> PositionIn : register(t109);
Buffer<uint> TexcoordIn : register(t110);
Buffer<float4> ObjectToWorld : register(t112);
RWBuffer<uint> PositionOut : register(u0);
RWBuffer<uint> TexcoordOut : register(u1);
#if BLEND_WORDS > 0
Buffer<uint> BlendIn : register(t111);
RWBuffer<uint> BlendOut : register(u2);
#endif

float3 Position(uint index)
{
    uint offset = index * POSITION_WORDS;
    return asfloat(uint3(PositionIn[offset], PositionIn[offset + 1], PositionIn[offset + 2]));
}

float3 Rotate(float3 value, float3 axis, float angle)
{
    float c, s;
    sincos(angle, s, c);
    return value * c + cross(axis, value) * s + axis * dot(axis, value) * (1 - c);
}

float3 ToLiveSpace(float3 world)
{
    uint rows;
    ObjectToWorld.GetDimensions(rows);
    if (rows >= 3)
    {
        float3 a = ObjectToWorld[0].xyz;
        float3 b = ObjectToWorld[1].xyz;
        float3 c = ObjectToWorld[2].xyz;
        float3 x = cross(b, c);
        float3 y = cross(c, a);
        float3 z = cross(a, b);
        float determinant = dot(a, x);
        if (isfinite(determinant) && abs(determinant) > 1e-6)
            return float3(dot(x, world), dot(y, world), dot(z, world)) / determinant;
    }
    return float3(world.x, -world.z, world.y);
}

[numthreads(64, 1, 1)]
void main(uint3 id : SV_DispatchThreadID)
{
    uint face = id.x + id.y * (65535u * 64u);
    if (face >= FACE_COUNT)
        return;
    uint4 data = Faces[face];
    float3 a = Position(data.x), b = Position(data.y), c = Position(data.z);
    float3 center = (a + b + c) / 3;
    float4 state = IniParams[508];
    float phaseRank = (float)(data.w - FIRST_RANK);
    float rank = (phaseRank + 0.5) / (RANK_SPAN - 0.5);
    bool reveal = state.z != 0;
    float age = state.y * (DURATION + FALL_TIME) - rank * DURATION;
    float growth = saturate(phaseRank + 1 - state.y * RANK_SPAN);
    bool detached = !reveal && age >= 0;
    float scale = reveal ? growth : 1;
    float3 displacement = 0;
    if (detached)
    {
        float shrink = saturate(1 - age / SHRINK_TIME);
        float fade = saturate(1 - age / FADE_TIME);
        // Use projected area for fade on opaque draws. The same triangle is
        // sent to the native material, depth, glow and TTL passes.
        scale = shrink * sqrt(fade);
        float3 launch = float3(PEEL_DIRECTION.x, -abs(PEEL_DIRECTION.z), -PEEL_DIRECTION.y);
        displacement = ToLiveSpace(launch * SPEED * age + float3(0, -0.5 * GRAVITY * age * age, 0));
    }

    [unroll]
    for (uint corner = 0; corner < 3; ++corner)
    {
        uint src = data[corner];
        uint dst = OUTPUT_BASE + face * 3 + corner;
        float3 relative = (corner == 0 ? a : corner == 1 ? b : c) - center;
        if (detached)
        {
            float sign = (data.w & 1) ? 1 : -1;
            relative = Rotate(relative, normalize(float3(0.73, 0.31, 0.61)), age * SPIN * sign);
        }
        bool intact = reveal ? scale == 1 : !detached;
        uint3 xyz = intact
            ? uint3(PositionIn[src * POSITION_WORDS], PositionIn[src * POSITION_WORDS + 1], PositionIn[src * POSITION_WORDS + 2])
            : asuint(center + relative * scale + displacement);
        PositionOut[dst * POSITION_WORDS] = xyz.x;
        PositionOut[dst * POSITION_WORDS + 1] = xyz.y;
        PositionOut[dst * POSITION_WORDS + 2] = xyz.z;
        for (uint lane = 3; lane < POSITION_WORDS; ++lane)
            PositionOut[dst * POSITION_WORDS + lane] = PositionIn[src * POSITION_WORDS + lane];
        for (uint uvLane = 0; uvLane < TEXCOORD_WORDS; ++uvLane)
            TexcoordOut[dst * TEXCOORD_WORDS + uvLane] = TexcoordIn[src * TEXCOORD_WORDS + uvLane];
#if BLEND_WORDS > 0
        for (uint blendLane = 0; blendLane < BLEND_WORDS; ++blendLane)
            BlendOut[dst * BLEND_WORDS + blendLane] = BlendIn[src * BLEND_WORDS + blendLane];
#endif
    }
}
