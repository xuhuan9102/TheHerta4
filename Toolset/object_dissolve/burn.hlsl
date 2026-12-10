Texture1D<float4> IniParams : register(t120);
Texture2D<float4> Mask : register(t119);

#ifdef COMPUTE_SHADER
#ifdef COMBINE_TTL
Texture2D<float4> CoverageIn : register(t118);
RWTexture2D<float4> TTLMask : register(u0);

float OriginalMask(float2 uv, uint channel, bool invert)
{
    uint width, height;
    Mask.GetDimensions(width, height);
    if (!width || !height)
        return 0;
    int2 size = int2(width, height);
    float2 p = uv * size - 0.5;
    int2 corner = int2(floor(p));
    float2 f = frac(p);
    int2 a = int2(corner.x < 0 ? size.x - 1 : corner.x, corner.y < 0 ? size.y - 1 : corner.y);
    int2 b = int2(a.x + 1 == size.x ? 0 : a.x + 1, a.y + 1 == size.y ? 0 : a.y + 1);
    float bottom = lerp(Mask.Load(int3(a, 0))[channel],
                        Mask.Load(int3(b.x, a.y, 0))[channel], f.x);
    float top = lerp(Mask.Load(int3(a.x, b.y, 0))[channel],
                     Mask.Load(int3(b, 0))[channel], f.x);
    float opacity = saturate(lerp(bottom, top, f.y));
    return invert ? 1 - opacity : opacity;
}

[numthreads(8, 8, 1)]
void main(uint3 tid : SV_DispatchThreadID)
{
    uint width, height;
    TTLMask.GetDimensions(width, height);
    if (tid.x >= width || tid.y >= height)
        return;

    float4 state = IniParams[508];
    float2 uv = (float2(tid.xy) + 0.5) / float2(width, height);
    float alive = CoverageIn.Load(int3(tid.xy, 0)).x;
    bool invert = state.w != 0;
    float original = OriginalMask(uv, (uint)clamp(state.z, 0, 3), invert);
    float combined = 1 - (1 - original) * alive;
    TTLMask[tid.xy] = invert ? 1 - combined : combined;
}
#else
RWTexture2D<float4> Coverage : register(u0);

float Hash(float2 cell)
{
    return frac(sin(dot(cell, float2(127.1, 311.7))) * 43758.5453);
}

float Noise(float2 p)
{
    float2 i = floor(p);
    float2 f = frac(p);
    f = f * f * (3 - 2 * f);
    return lerp(lerp(Hash(i), Hash(i + float2(1, 0)), f.x),
                lerp(Hash(i + float2(0, 1)), Hash(i + 1), f.x), f.y);
}

float Field(float2 uv)
{
    float2 p = uv * NOISE_SCALE;
    float value = 0, weight = 1, total = 0;
    [unroll]
    for (uint i = 0; i < NOISE_OCTAVES; ++i)
    {
        value += Noise(p) * weight;
        total += weight;
        weight *= 0.5;
        p = p * 2.11 + float2(7.3, 1.9);
    }
    return value / total;
}

[numthreads(8, 8, 1)]
void main(uint3 tid : SV_DispatchThreadID)
{
    uint width, height;
    Coverage.GetDimensions(width, height);
    if (tid.x >= width || tid.y >= height)
        return;

    float4 state = IniParams[508];
    float2 uv = (float2(tid.xy) + 0.5) / float2(width, height);
    float delta = Field(uv) - lerp(-EDGE_WIDTH, 1 + EDGE_WIDTH, state.y);
    float alive = smoothstep(-EDGE_SOFTNESS, EDGE_SOFTNESS, delta);
    float edge = alive * (1 - smoothstep(0, EDGE_WIDTH, max(0, delta)));
    Coverage[tid.xy] = float4(alive, edge, 0, 0);
}
#endif
#endif

#ifdef PIXEL_SHADER
float4 main(float2 uv : TEXCOORD0) : SV_Target0
{
    uint width, height;
    Mask.GetDimensions(width, height);
    if (!width || !height)
        discard;
    float edge = Mask.Load(int3(int2(frac(uv) * float2(width, height)), 0)).y;
    clip(edge - 0.001);
    return float4(EDGE_COLOR * edge * EDGE_STRENGTH, 0);
}
#endif
