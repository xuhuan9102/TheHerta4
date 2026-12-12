#define main OriginalClothMain
#define STATIC_PHASE 0
#include "cloth_nodes.hlsl"
#undef main

// A proxy has a rest frame before its first grab. The shared cursor advances
// once per frame, while each render slot carries its own integration history.
[numthreads(1,1,1)]
void main()
{
    if (PaletteDecision[0].w < .5) return;
    uint root = Representatives[0];
    Blend skin;
    skin.weights = OriginalBlend[root*2];
    skin.indices = asuint(OriginalBlend[root*2+1]);
    float4 x, y, z;
    Rows(skin, x, y, z);
    float scale = max((length(x.xyz) + length(y.xyz) + length(z.xyz)) / 3, .001);
    State[5] = float4(SafeUnit(Rotate(x,y,z,Config[6].xyz), Config[6].xyz), 0);
    if (IniParams[126].w > .5) Control();
    uint slot = (uint)clamp(round(IniParams[118].w), 1, 2);
    float4 last = State[16+slot];
    float2 progress = saturate(State[0].xy);
    float amount = PROXY_TWO_ENDS ? saturate(progress.x + progress.y) : progress.x;
    bool cold = last.w != State[2].x || last.x <= 1e-5;
    float previous = cold ? 0 : last.x;
    float dt = clamp(IniParams[117].z, 1.0/240, 1.0/30);
    State[8] = float4(previous, amount, scale, dt);
    float2 before = cold ? 0 : float2(last.x-last.z, last.z);
    float2 after = PROXY_TWO_ENDS ? progress : float2(amount,0);
    State[9] = float4(cold, any(abs(before - after) > 1e-7), IniParams[124].x - last.y, ClothGap());
    State[10] = float4(before,after);
    State[16+slot] = float4(amount, IniParams[124].x, after.y, State[2].x);
}
