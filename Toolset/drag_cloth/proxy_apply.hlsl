#include "constants.hlsli"
#include "common.hlsli"

Buffer<uint> ProxyRows : register(t28);
Buffer<float4> Followers : register(t29);
Buffer<float4> Pose : register(t30);
Buffer<float4> State : register(t77);
Buffer<float4> PaletteDecision : register(t96);
RWBuffer<float> Output : register(u0);
RWBuffer<float4> Contact : register(u1);

// The render mesh can cross the body between neighbouring sleeve rings.
// Search only the local neighbourhood in the current posed body BVH.
float3 DisplayContact(float3 p, float gap, float scale)
{
    uint leaves = (uint)IniParams[115].y, count;
    BodyOrder.GetDimensions(count);
    if (leaves == 0) return 0;
    float best = .022 * scale;
    best *= best;
    float3 delta = 0, normal = 0;
    uint node = 1;
    [loop] while (node > 0)
    {
        float3 lo = BodyBounds[node*2].xyz, hi = BodyBounds[node*2+1].xyz;
        float3 outside = max(0, max(lo-p,p-hi));
        if (all(lo <= hi) && dot(outside,outside) < best)
        {
            if (node < leaves) { node *= 2; continue; }
            if (node-leaves < count)
            {
                uint at = BodyOrder[node-leaves]*3;
                Vertex a = Source[BodyVertices[at]], b = Source[BodyVertices[at+1]], c = Source[BodyVertices[at+2]];
                float3 q, w;
                ClosestTriangle(p,a.position,b.position,c.position,q,w);
                float d = dot(p-q,p-q);
                if (d < best)
                {
                    best = d;
                    delta = p-q;
                    normal = SafeUnit(a.normal*w.x+b.normal*w.y+c.normal*w.z,0);
                }
            }
        }
        [loop] while (node > 1 && (node & 1)) node >>= 1;
        if (node == 1) break;
        node++;
    }
    return normal * clamp(gap-dot(delta,normal),0,.016*scale);
}

float4 Patch(uint4 ids, float2 uv)
{
    return lerp(lerp(Pose[ids.x], Pose[ids.y], uv.x), lerp(Pose[ids.z], Pose[ids.w], uv.x), uv.y);
}

[numthreads(128, 1, 1)]
void main(uint3 id : SV_DispatchThreadID)
{
    uint count, nativeCount, stride, outputCount;
    ProxyRows.GetDimensions(count);
    Source.GetDimensions(nativeCount, stride);
    Output.GetDimensions(outputCount);
    float progress = State[8].y;
    if (id.x >= count || progress <= 1e-5 || PaletteDecision[0].w < .5 ||
        stride != VERTEX_STRIDE || outputCount != (nativeCount - CROSS_BODY_COUNT) * VERTEX_FLOATS)
        return;
    uint row = ProxyRows[id.x];
    if (row >= nativeCount - CROSS_BODY_COUNT) return;
    Vertex source = Source[row];
    float3 p = 0, normal = 0;
    float3 contactAxis = 0, contactTangent = 0;
    float active = 0, edgeLift = 0;
    [unroll] for (uint branch = 0; branch < PROXY_BRANCHES; ++branch)
    {
        uint start = (branch * count + id.x) * 3;
        float4 binding = Followers[start];
        if (binding.w <= 0) continue;
        float4 offset = Followers[start+1];
        float4 direction = Followers[start+2];
        uint i = branch * PROXY_COUNT + (uint)binding.x;
        uint j = i % PROXY_SIDES == PROXY_SIDES-1 ? i+1-PROXY_SIDES : i+1;
        uint4 ids = uint4(i,j,i+PROXY_SIDES,j+PROXY_SIDES) * 5 + 2;
        float2 uv = binding.yz;
        float3 a = Pose[ids.x].xyz, b = Pose[ids.y].xyz;
        float3 c = Pose[ids.z].xyz, d = Pose[ids.w].xyz;
        float4 support = Patch(ids+2,uv);
        float3 outward = SafeUnit(support.xyz, source.normal);
        float3 around = SafeUnit(lerp(b-a,d-c,uv.y), source.tangent.xyz);
        float3 n = SafeUnit(cross(around,lerp(c-a,d-b,uv.x)), outward);
        if (dot(n,outward) < 0) n = -n;
        float3x3 basis = float3x3(around, cross(n,around), n);
        float4 center = Patch(ids,uv);
        float3 residual = mul(offset.xyz * center.w, basis);
        if (direction.w > 0)
        {
            // Thickness and cap interiors follow the contact frame while
            // surface shading follows the simulated wrinkles.
            float3 tangent = lerp(Pose[ids.y+1].xyz-Pose[ids.x+1].xyz,
                                  Pose[ids.w+1].xyz-Pose[ids.z+1].xyz, uv.y);
            float3 axis = Patch(ids+1,float2(uv.x,1)).xyz - Patch(ids+1,float2(uv.x,0)).xyz;
            tangent = SafeUnit(tangent, around);
            float3 face = SafeUnit(cross(tangent,axis), outward);
            float3x3 contactBasis = float3x3(tangent, cross(face,tangent), face);
            residual = mul(offset.xyz * center.w, contactBasis);
            float ratio = saturate(length(axis) * Config[7].w / max(center.w, .001));
            edgeLift += binding.w * length(lerp(b-a,d-c,uv.y)) * (direction.w-1);
            axis = SafeUnit(axis, State[5].xyz);
            residual -= axis * (dot(residual,axis) * (1-ratio));
            if (offset.w < 0) basis = contactBasis;
        }
        float3 result = center.xyz + residual;
        if (offset.w >= 0)
        {
            float4 contact = Patch(ids+1,uv);
            result += outward * max(0, contact.w + offset.w*center.w - dot(result-contact.xyz,outward));
        }
        // Preserve the authored shoe/foot outside the moving strip. Ease
        // only the contact correction over the first few millimetres.
        float weight = smoothstep(0, .006, abs(support.w));
        active += binding.w * weight;
        contactAxis += binding.w * outward;
        contactTangent += binding.w * around;
        float3 initial = source.position - State[5].xyz * (support.w * center.w);
        p += binding.w * lerp(initial, result, weight);
        normal += binding.w * lerp(source.normal, mul(direction.xyz, basis), weight);
    }
    if (!all(isfinite(p)))
        return;
    float3 axis = SafeUnit(contactAxis,source.normal);
    float3 up = SafeUnit(cross(axis,contactTangent),State[5].xyz);
    float3x3 frame = float3x3(cross(up,axis),up,axis);
    float scale = max(State[8].z, .001);
    if (State[9].y > .5)
    {
        float3 correction = 0;
        if (active > 0)
            correction = active * DisplayContact(p, State[9].w*scale + min(edgeLift,.005*scale), scale);
        Contact[id.x] = float4(mul(frame,correction)/scale,State[2].x);
        p += correction;
    }
    else
    {
        float4 cached = Contact[id.x];
        if (cached.w == State[2].x) p += mul(cached.xyz*scale,frame);
    }
    if (!all(isfinite(normal)) || dot(normal, normal) < 1e-8)
        normal = all(isfinite(source.normal)) && dot(source.normal, source.normal) > 1e-8
            ? source.normal : float3(0, 0, 1);
    normal = normalize(normal);
    float3 tangent = source.tangent.xyz - normal * dot(source.tangent.xyz, normal);
    if (dot(tangent, tangent) > 1e-8)
        tangent = normalize(tangent);
    else
        tangent = normalize(cross(normal, abs(normal.z) < .8 ? float3(0,0,1) : float3(0,1,0)));
    uint at = row * VERTEX_FLOATS;
    Output[at + POSITION_OFFSET] = p.x;
    Output[at + POSITION_OFFSET + 1] = p.y;
    Output[at + POSITION_OFFSET + 2] = p.z;
    Output[at + NORMAL_OFFSET] = normal.x;
    Output[at + NORMAL_OFFSET + 1] = normal.y;
    Output[at + NORMAL_OFFSET + 2] = normal.z;
    Output[at + TANGENT_OFFSET] = tangent.x;
    Output[at + TANGENT_OFFSET + 1] = tangent.y;
    Output[at + TANGENT_OFFSET + 2] = tangent.z;
}
