#include "constants.hlsli"
#include "common.hlsli"

Buffer<float4> State : register(t77);
Buffer<float4> Nodes : register(t28);
Buffer<float4> BodyCuts : register(t29);
Buffer<float4> PaletteDecision : register(t96);
RWBuffer<float4> Pose : register(u0);

// Each ring wraps at the seam. One thread owns one particle, so a complete
// Jacobi sweep needs no global atomics, readback or additional dispatches.
groupshared float3 RestPosition[PROXY_COUNT];
groupshared float3 Position[PROXY_COUNT];

float3 BodyPoint(uint branch, uint row, uint column)
{
    uint at = ((branch * PROXY_LEVELS + row) * PROXY_SIDES + column) * 3;
    uint4 id = asuint(BodyCuts[at]);
    float4 w = BodyCuts[at+1];
    float3 p = Source[id.x].position*w.x + Source[id.y].position*w.y
             + Source[id.z].position*w.z + Source[id.w].position*w.w;
    return p + State[5].xyz * (BodyCuts[at+2].x * State[8].z);
}

float3 ProjectEdge(uint i, uint j, float stiffness, float minRatio)
{
    float3 d = Position[j] - Position[i];
    float rest = distance(RestPosition[i], RestPosition[j]);
    float len = max(length(d), 1e-7);
    return d * (stiffness * (len - clamp(len, rest*minRatio, rest)) / len);
}

float3 Limit(float3 v, float limit)
{
    return v * min(1, limit / max(length(v), 1e-7));
}

[numthreads(PROXY_COUNT,1,1)]
void main(uint3 group : SV_GroupID, uint i : SV_GroupIndex)
{
    float4 frame = State[8];
    float4 step = State[9];
    if (PaletteDecision[0].w < .5 || frame.y <= 1e-5) return;
    uint index = group.x * PROXY_COUNT + i;
    uint at = index * 5;
    uint ring = i / PROXY_SIDES, col = i % PROXY_SIDES;
    uint left = (col + PROXY_SIDES - 1) % PROXY_SIDES, right = (col + 1) % PROXY_SIDES;
    float4 rest = Nodes[index*2], params = Nodes[index*2+1];
    float scale = frame.z;
    float2 drive = PROXY_TWO_ENDS ? float2(params.y, params.y-1) : float2(1,0);
    float level = clamp(rest.w - dot(State[10].zw,drive)*params.x, 0, PROXY_LEVELS-1);
    uint lo = min((uint)level, PROXY_LEVELS-2);
    float u = level - lo;
    float3 a = BodyPoint(group.x, lo, col), b = BodyPoint(group.x, lo+1, col);
    float3 body = lerp(a, b, u);
    float3 across = lerp(BodyPoint(group.x, lo, right) - BodyPoint(group.x, lo, left),
                         BodyPoint(group.x, lo+1, right) - BodyPoint(group.x, lo+1, left), u);
    float3 up = SafeUnit(b - a, State[5].xyz);
    float3 radial = SafeUnit(cross(across, up), Source[asuint(BodyCuts[((group.x*PROXY_LEVELS+lo)*PROXY_SIDES+col)*3].x)].normal);
    float3 around = SafeUnit(cross(up, radial), float3(1,0,0));
    float3x3 basis = float3x3(around, up, radial);
    float3 target = body + radial * ((step.w + params.w) * scale);
    float3 offset = step.x > .5 ? 0 : Pose[at].xyz;
    float3 velocity = step.x > .5 || step.z > .06 ? 0 : Pose[at+1].xyz;
    float3 p = target + mul(offset * scale, basis);
    // Parked garments only transport the last local displacement with the
    // current body. Moving a different region cannot relax this sleeve.
    if (step.y > .5)
    {
        float4 mat = ClothMaterial();
        float dt = frame.w;
        float stretch = rcp(1 + mat.x/(dt*dt));
        float bend = rcp(1 + mat.y/(dt*dt));
        float2 change = State[10].zw - State[10].xy;
        float travel = params.z * dot(change, drive);
        float rowSize = abs(Nodes[2*(group.x*PROXY_COUNT+PROXY_SIDES)].z - Nodes[2*group.x*PROXY_COUNT].z);
        // Bound axial slip by the space left between *compressed* rings.
        // The original row spacing lets a fast reversal turn folds inside out.
#if PROXY_TWO_ENDS
        float spacing = rowSize * (1 - frame.y * (1-Config[13].w));
#else
        float lowerTravel = Nodes[2*(ring == 0 ? index : index-PROXY_SIDES)+1].z;
        float upperTravel = Nodes[2*(i+PROXY_SIDES < PROXY_COUNT ? index+PROXY_SIDES : index)+1].z;
        float spacing = max(0, rowSize - frame.y*max(params.z-lowerTravel,upperTravel-params.z));
#endif
        bool pinned = ring == 0 || ring == PROXY_COUNT/PROXY_SIDES-1;
        float3 goal = target;
#if !PROXY_SLIDE
        pinned = pinned || params.y >= .99999;
        float4 folds = ClothFolds();
        float phase = 6.2831853 * rest.z / max(folds.y, 2.1*rowSize);
        float gather = saturate(4*params.y*(1-params.y));
        goal += radial * (scale * folds.x * folds.z * gather * frame.y * (.5 + .5*cos(phase)));
#endif
        // Advect with the contact frame immediately, retaining only bounded
        // local inertia. A single large pointer jump still reaches the cuff.
        float3 prediction = velocity * (dt * pow(mat.z, dt*60));
        prediction.y += travel * .35;
        p += mul(Limit(prediction, .35*rowSize) * scale, basis);
        p = pinned ? target : lerp(p, goal, .28);
        RestPosition[i] = rest.xyz * scale;
        Position[i] = p;
        GroupMemoryBarrierWithGroupSync();
        uint l = ring*PROXY_SIDES + left, r = ring*PROXY_SIDES + right;
        float width = min(distance(RestPosition[i],RestPosition[l]), distance(RestPosition[i],RestPosition[r]));
        float2 limit = .32 * float2(width, spacing*scale);
        uint iters = IniParams[125].x < .5 || any(abs(change) > .08) ? 8 : 4;
        [loop] for (uint passIndex = 0; passIndex < iters; ++passIndex)
        {
            if (!pinned)
            {
                float3 tension = ProjectEdge(i,l,stretch,.95) + ProjectEdge(i,r,stretch,.95);
                tension += ProjectEdge(i,i-PROXY_SIDES,stretch,mat.w) + ProjectEdge(i,i+PROXY_SIDES,stretch,mat.w);
                float3 shear = ProjectEdge(i,l-PROXY_SIDES,stretch,0) + ProjectEdge(i,r-PROXY_SIDES,stretch,0)
                             + ProjectEdge(i,l+PROXY_SIDES,stretch,0) + ProjectEdge(i,r+PROXY_SIDES,stretch,0);
                float3 curvature = ProjectEdge(i,ring*PROXY_SIDES+(left+PROXY_SIDES-1)%PROXY_SIDES,bend,mat.w)
                                 + ProjectEdge(i,ring*PROXY_SIDES+(right+1)%PROXY_SIDES,bend,mat.w);
                if (ring >= 2) curvature += ProjectEdge(i,i-2*PROXY_SIDES,bend,mat.w);
                if (i+2*PROXY_SIDES < PROXY_COUNT) curvature += ProjectEdge(i,i+2*PROXY_SIDES,bend,mat.w);
                p += .14 * tension + .065 * (shear + curvature);
#if PROXY_SELF
                // Folds stack along the axis. Check non-neighbouring rings
                // on this meridian without a global particle-pair search.
                [loop] for (uint j = col; j < PROXY_COUNT; j += PROXY_SIDES)
                {
                    if (abs((int)j-(int)i) <= PROXY_SIDES) continue;
                    float3 d = p - Position[j];
                    float len = max(length(d), 1e-7);
                    p += d * (.5 * max(.004*scale-len, 0) / len);
                }
#endif
                p = lerp(p, goal, .12);
                float3 local = mul(basis, p - target);
                // Limit tangential drift to the support patch and enforce
                // unilateral body contact after every constraint iteration.
                local.xy = clamp(local.xy, -limit, limit);
                local.z = clamp(local.z, -params.w*scale, .04*scale);
                p = target + mul(local, basis);
            }
            GroupMemoryBarrierWithGroupSync();
            Position[i] = p;
            GroupMemoryBarrierWithGroupSync();
        }
        float3 next = mul(basis, p - target) / scale;
        if (!all(isfinite(next))) { next = 0; p = target; }
        Pose[at] = float4(next, frame.y);
        Pose[at+1] = float4(Limit((next-offset)/dt, .6), State[2].x);
    }
    else Pose[at+1] = 0;
    Pose[at+2] = float4(p, scale);
    Pose[at+3] = float4(body, step.w*scale);
    Pose[at+4] = float4(radial, params.z * dot(State[10].zw, drive));
}
