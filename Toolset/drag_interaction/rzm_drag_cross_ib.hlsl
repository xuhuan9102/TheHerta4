// Local draw rows stay untouched. Re-skin the selected remote Position rows
// with this draw's palette so calibrated carriers share the same object space.
struct VertexAttributes { float3 position; float3 normal; float4 tangent; };
StructuredBuffer<VertexAttributes> Local : register(t24);
StructuredBuffer<VertexAttributes> Body : register(t28);
Buffer<uint> Rows : register(t29);
Buffer<float4> Blend : register(t86);
Buffer<float4> Palette : register(t88);
RWStructuredBuffer<VertexAttributes> Combined : register(u0);
#if WITH_BIND
StructuredBuffer<VertexAttributes> LocalBind : register(t111);
RWStructuredBuffer<VertexAttributes> CombinedBind : register(u1);
#endif

[numthreads(256, 1, 1)]
void main(uint3 thread : SV_DispatchThreadID)
{
    uint i = thread.x;
    if (i < LOCAL_COUNT)
    {
        Combined[i] = Local[i];
#if WITH_BIND
        CombinedBind[i] = LocalBind[i];
#endif
        return;
    }
    i -= LOCAL_COUNT;
    if (i >= BODY_COUNT) return;
    uint row = BODY_START + i;
    VertexAttributes v = Body[Rows[i]];
#if WITH_BIND
    CombinedBind[row] = v;
#endif
    float4 weights = Blend[row * 2];
    uint4 ids = asuint(Blend[row * 2 + 1]);
    uint length;
    Palette.GetDimensions(length);
    float3 p = 0, n = 0;
    [unroll] for (uint k = 0; k < 4; ++k)
    {
        if (weights[k] <= 0 || ids[k] >= length / 3) continue;
        uint b = ids[k] * 3;
        float3x4 m = float3x4(Palette[b], Palette[b+1], Palette[b+2]);
        p += weights[k] * mul(m, float4(v.position, 1));
        n += weights[k] * mul((float3x3)m, v.normal);
    }
    v.position = p;
    v.normal = dot(n,n) > 1e-12 ? normalize(n) : v.normal;
    Combined[row] = v;
}
