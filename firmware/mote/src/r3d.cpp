#if defined(ESP_PLATFORM)
#pragma GCC optimize("O3")                // before the header, or what it has inline is not
#endif
#include "r3d.h"
#include <cstdlib>

namespace r3 {

static const float RING_IN = 202;           // the ring's furthest reach inward

Alloc mem = {malloc, malloc, nullptr};
const uint8_t BAYER[16] = {0, 8, 2, 10, 12, 4, 14, 6, 3, 11, 1, 9, 15, 7, 13, 5};

Rot Rot::operator*(const Rot& b) const {
    Rot o;
    for (int i = 0; i < 3; i++)
        for (int j = 0; j < 3; j++) o.m[i * 3 + j] = m[i * 3] * b.m[j] + m[i * 3 + 1] * b.m[3 + j] + m[i * 3 + 2] * b.m[6 + j];
    return o;
}
Rot rx(float a) { float c = cosf(a), s = sinf(a); Rot r; r.m[4] = c; r.m[5] = -s; r.m[7] = s; r.m[8] = c; return r; }
Rot ry(float a) { float c = cosf(a), s = sinf(a); Rot r; r.m[0] = c; r.m[2] = s; r.m[6] = -s; r.m[8] = c; return r; }
Rot rz(float a) { float c = cosf(a), s = sinf(a); Rot r; r.m[0] = c; r.m[1] = -s; r.m[3] = s; r.m[4] = c; return r; }

// ---- building meshes ----------------------------------------------------------------------------

Builder::Builder() : v((Vtx*)mem.big(sizeof(Vtx) * MAXV)), t((Tri*)mem.big(sizeof(Tri) * MAXT)) {}
Builder::~Builder() { free(v); free(t); }

int Builder::vert(const V3& p, const V3& n, float ao, float u, float w) {
    if (nv >= MAXV) return 0;
    v[nv] = {p.x, p.y, p.z, n.x, n.y, n.z, u, w, (uint8_t)(clamp(ao, 0, 1) * 255)};
    return nv++;
}

// The winding is made to agree with the normals.
void Builder::tri(int a, int b, int c, uint8_t flag) {
    if (nt >= MAXT || a == b || b == c || a == c) return;
    V3 pa(v[a].x, v[a].y, v[a].z), pb(v[b].x, v[b].y, v[b].z), pc(v[c].x, v[c].y, v[c].z);
    V3 g = cross(pb - pa, pc - pa);
    if (dot(g, g) < 1e-14f) return;
    V3 n(v[a].nx + v[b].nx + v[c].nx, v[a].ny + v[b].ny + v[c].ny, v[a].nz + v[b].nz + v[c].nz);
    if (dot(g, n) < 0) t[nt++] = {(uint16_t)a, (uint16_t)c, (uint16_t)b, flag};
    else t[nt++] = {(uint16_t)a, (uint16_t)b, (uint16_t)c, flag};
}

void Builder::lathe(const P* p, int n, int segs, float bevel, float fy0, float fy1, float fr) {
    struct R { float r, y, nr, ny, ao; bool bev; };           // bev: the strip up to the next ring is a bevel
    R ring[96];
    int k = 0;
    auto seg = [&](int i, float& dr, float& dy, float& len) {
        dr = p[i + 1].r - p[i].r;
        dy = p[i + 1].y - p[i].y;
        len = sqrtf(dr * dr + dy * dy);
        if (len < 1e-6f) len = 1e-6f;
        dr /= len;
        dy /= len;
    };
    for (int i = 0; i < n && k < 94; i++) {
        float ar = 0, ay = 0, al = 0, br = 0, by = 0, bl = 0;
        if (i > 0) seg(i - 1, ar, ay, al);
        if (i < n - 1) seg(i, br, by, bl);
        // going up the outside the surface's normal is (dy, -dr)
        if (i == 0) { ring[k++] = {p[i].r, p[i].y, by, -br, p[i].ao, false}; continue; }
        if (i == n - 1) { ring[k++] = {p[i].r, p[i].y, ay, -ar, p[i].ao, false}; continue; }
        if (ar * br + ay * by > 0.86f) {
            float nr = ay + by, ny = -ar - br, l = sqrtf(nr * nr + ny * ny);
            ring[k++] = {p[i].r, p[i].y, nr / l, ny / l, p[i].ao, false};
        } else {
            float d = fminf(bevel, fminf(al, bl) * 0.4f);
            ring[k++] = {p[i].r - ar * d, p[i].y - ay * d, ay, -ar, p[i].ao, true};
            ring[k++] = {p[i].r + br * d, p[i].y + by * d, by, -br, p[i].ao, false};
        }
    }
    int base = nv;
    for (int i = 0; i < k; i++)
        for (int j = 0; j < segs; j++) {
            float a = (float)j / segs * 2 * KPI, s = sinf(a), c = cosf(a), w = a > KPI ? a - 2 * KPI : a;
            vert({ring[i].r * s, ring[i].y, ring[i].r * c}, {ring[i].nr * s, ring[i].ny, ring[i].nr * c}, ring[i].ao, w * fr, ring[i].y);
        }
    for (int i = 0; i + 1 < k; i++)
        for (int j = 0; j < segs; j++) {
            int j2 = (j + 1) % segs, a = base + i * segs + j, b = base + i * segs + j2, c = base + (i + 1) * segs + j2, d = base + (i + 1) * segs + j;
            float mid = ((j + 0.5f) / segs) * 2 * KPI;
            if (mid > KPI) mid -= 2 * KPI;
            uint8_t f = ring[i].bev ? T_BEVEL : 0;
            if (fabsf(mid) < 1.35f && ring[i + 1].y > fy0 && ring[i].y < fy1) f |= T_FACE;
            quad(a, b, c, d, f);
        }
}

// The six sides of a box whose edges are rounded: each a grid whose outer lines are pulled in.
static void box_grid(Builder& B, const V3& h, float b, int nx, const std::nullptr_t*, void (*map)(void*, V3&, V3&, float&), void* ctx) {
    float hh[3] = {h.x, h.y, h.z};
    auto cuts = [&](int ax, float* out) {
        int n = 0;
        float e = hh[ax], in = e - b;
        out[n++] = -e;
        int inner = ax == 0 ? nx : 1;
        for (int i = 0; i <= inner; i++) out[n++] = -in + 2 * in * i / inner;
        out[n++] = e;
        return n;
    };
    for (int face = 0; face < 6; face++) {
        int ax = face / 2, u = (ax + 1) % 3, w = (ax + 2) % 3;
        float cu[16], cw[16];
        int nu = cuts(u, cu), nw = cuts(w, cw), first = B.nv;
        for (int i = 0; i < nu; i++)
            for (int j = 0; j < nw; j++) {
                float q[3], c[3];
                q[ax] = (face & 1) ? hh[ax] : -hh[ax];
                q[u] = cu[i];
                q[w] = cw[j];
                for (int k = 0; k < 3; k++) c[k] = clamp(q[k], -(hh[k] - b), hh[k] - b);
                V3 n = norm({q[0] - c[0], q[1] - c[1], q[2] - c[2]}), p(c[0] + n.x * b, c[1] + n.y * b, c[2] + n.z * b);
                float ao = 1;
                map(ctx, p, n, ao);
                B.vert(p, n, ao);
            }
        for (int i = 0; i + 1 < nu; i++)
            for (int j = 0; j + 1 < nw; j++) {
                bool edge = i == 0 || j == 0 || i == nu - 2 || j == nw - 2;
                int a = first + i * nw + j;
                B.quad(a, a + 1, a + nw + 1, a + nw, edge ? T_BEVEL : 0);
            }
    }
}

void Builder::box(const V3& h, float b, const V3& at, const Rot& rot, int nx) {
    struct C { V3 at; Rot r; } c{at, rot};
    box_grid(*this, h, b, nx, nullptr, [](void* p, V3& q, V3& n, float&) {
        C& c = *(C*)p;
        q = c.r * q + c.at;
        n = c.r * n;
    }, &c);
}

void Builder::arcbox(float a0, float a1, float r0, float r1, float y0, float y1, float b, int nx, float ao_in) {
    struct C { float am, rm, ym, k, y0, y1, ao, r0; } c{(a0 + a1) / 2, (r0 + r1) / 2, (y0 + y1) / 2, 0, y0, y1, ao_in, r0};
    c.k = 1.0f / r1;                                          // the arc's length is right on the outside
    V3 h((a1 - a0) / 2 * r1, (y1 - y0) / 2, (r1 - r0) / 2);
    box_grid(*this, h, b, nx, nullptr, [](void* p, V3& q, V3& n, float& ao) {
        C& c = *(C*)p;
        float a = c.am + q.x * c.k, r = c.rm + q.z, s = sinf(a), k = cosf(a);
        float up = sat((q.y + c.ym - c.y0) / (c.y1 - c.y0));
        ao = n.z < -0.5f ? mix(c.ao * 0.7f, c.ao, up) : mix(0.8f, 1.0f, sat(up * 2));
        q = {r * s, q.y + c.ym, r * k};
        n = {n.x * k + n.z * s, n.y, -n.x * s + n.z * k};
    }, &c);
}

void Builder::ball(const V3& at, const V3& r, int seg, int ring) {
    int base = nv;
    for (int i = 0; i <= ring; i++)
        for (int j = 0; j < seg; j++) {
            float a = (float)i / ring * KPI, b = (float)j / seg * 2 * KPI;
            V3 n(sinf(a) * sinf(b), cosf(a), sinf(a) * cosf(b));
            vert({at.x + n.x * r.x, at.y + n.y * r.y, at.z + n.z * r.z}, norm({n.x / r.x, n.y / r.y, n.z / r.z}));
        }
    for (int i = 0; i < ring; i++)
        for (int j = 0; j < seg; j++) {
            int j2 = (j + 1) % seg;
            quad(base + i * seg + j, base + i * seg + j2, base + (i + 1) * seg + j2, base + (i + 1) * seg + j);
        }
}

void Builder::torus(float R, float r, int seg, int ring, float a0, float a1) {     // in the xy plane
    int base = nv;
    for (int i = 0; i <= seg; i++) {
        float a = a0 + (a1 - a0) * i / seg, s = sinf(a), c = cosf(a);
        for (int j = 0; j < ring; j++) {
            float b = (float)j / ring * 2 * KPI, cb = cosf(b), sb = sinf(b);
            vert({(R + r * cb) * s, (R + r * cb) * c, r * sb}, {cb * s, cb * c, sb});
        }
    }
    for (int i = 0; i < seg; i++)
        for (int j = 0; j < ring; j++) {
            int j2 = (j + 1) % ring;
            quad(base + i * ring + j, base + i * ring + j2, base + (i + 1) * ring + j2, base + (i + 1) * ring + j);
        }
}

void Builder::cubes(const V3& lo, const V3& hi, float size, bool (*inside)(const V3&, void*), void* ctx, float fy0, float fy1) {
    static const V3 N[6] = {{1, 0, 0}, {-1, 0, 0}, {0, 1, 0}, {0, -1, 0}, {0, 0, 1}, {0, 0, -1}};
    for (float y = lo.y + size / 2; y < hi.y; y += size)
        for (float z = lo.z + size / 2; z < hi.z; z += size)
            for (float x = lo.x + size / 2; x < hi.x; x += size) {
                V3 c(x, y, z);
                if (!inside(c, ctx)) continue;
                uint32_t q = hash((uint32_t)nv * 77 + 5);
                float tone = 0.74f + (q & 15) / 58.0f;       // no two cubes quite alike
                for (int f = 0; f < 6; f++) {
                    if (f == 3 || inside(c + N[f] * size, ctx)) continue;
                    V3 n = N[f], u = f < 2 ? V3(0, 0, 1) : V3(1, 0, 0), w = cross(n, u), m = c + n * (size / 2);
                    float h = size / 2;
                    int v0 = nv;
                    for (int k = 0; k < 4; k++) {
                        V3 p = m + u * (k == 0 || k == 3 ? -h : h) + w * (k < 2 ? -h : h);
                        vert(p, norm(n + V3(x, y * .35f, z) * 0.34f), tone, p.x, p.y);
                    }
                    quad(v0, v0 + 1, v0 + 2, v0 + 3, f == 4 && y > fy0 && y < fy1 && z > 0 ? T_FACE : 0);
                }
            }
}

void Builder::facet() {
    const int n = nt;
    Vtx* o = (Vtx*)mem.big(sizeof(Vtx) * nv);
    if (!o) return;
    memcpy(o, v, sizeof(Vtx) * nv);
    nv = 0;
    for (int i = 0; i < n && nv + 3 <= MAXV; i++) {
        const Vtx *a = &o[t[i].a], *b = &o[t[i].b], *c = &o[t[i].c];
        V3 g = norm(cross(V3(b->x - a->x, b->y - a->y, b->z - a->z), V3(c->x - a->x, c->y - a->y, c->z - a->z)));
        const Vtx* k[3] = {a, b, c};
        for (int j = 0; j < 3; j++) { v[nv + j] = *k[j]; v[nv + j].nx = g.x; v[nv + j].ny = g.y; v[nv + j].nz = g.z; }
        t[i].a = (uint16_t)nv; t[i].b = (uint16_t)(nv + 1); t[i].c = (uint16_t)(nv + 2);
        nv += 3;
    }
    free(o);
}

Mesh Builder::done() {
    Mesh m;
    m.nv = nv;
    m.nt = nt;
    m.v = (Vtx*)mem.big(sizeof(Vtx) * nv);
    m.t = (Tri*)mem.big(sizeof(Tri) * nt);
    memcpy(m.v, v, sizeof(Vtx) * nv);
    memcpy(m.t, t, sizeof(Tri) * nt);
    nv = nt = 0;
    return m;
}

// ---- shading ------------------------------------------------------------------------------------
// A matcap is a picture of a lit ball: a surface takes the ball's shade where the ball faces the
// same way. Low byte the shade, high byte the rim light.

static const int CAP_N = 96;
static uint16_t* caps_ = nullptr;

uint32_t lerp(uint32_t a, uint32_t b, float t) {
    t = sat(t);
    uint32_t o = 0;
    for (int s = 0; s < 24; s += 8) {
        float x = (a >> s) & 255, y = (b >> s) & 255;
        o |= (uint32_t)(x + (y - x) * t + 0.5f) << s;
    }
    return o;
}

void make_cap(int cap) {
    if (!caps_) caps_ = (uint16_t*)mem.fast(CAP_N * CAP_N * 2);
    if (!caps_) caps_ = (uint16_t*)mem.big(CAP_N * CAP_N * 2);
    const V3 key = norm({-0.55f, 0.62f, 0.62f}), hk = norm(key + V3(0, 0, 1)), soft = norm({0.7f, -0.1f, 0.5f}), hs = norm(V3(0.75f, 0.45f, 0.35f) + V3(0, 0, 1));
        for (int j = 0; j < CAP_N; j++)
            for (int i = 0; i < CAP_N; i++) {
                float x = (i + 0.5f) / CAP_N * 2 - 1, y = (j + 0.5f) / CAP_N * 2 - 1, d = x * x + y * y;
                if (d > 0.995f) { float l = sqrtf(d / 0.995f); x /= l; y /= l; d = 0.995f; }
                V3 n(x, y, sqrtf(1 - d));
                float shade = 0, rim = 0;
                float wrap = sat((dot(n, key) + 0.35f) / 1.35f), fill = sat(dot(n, soft)), fres = powf(1 - n.z, 2.2f);
                if (cap == CAP_SATIN) {
                    shade = 0.02f + 0.72f * powf(wrap, 1.7f) + 0.05f * (n.y * 0.5f + 0.5f) + 0.05f * fill;
                    shade *= 1 - 0.55f * fres;
                    shade += 0.52f * powf(sat(dot(n, hk)), 70) + 0.10f * powf(sat(dot(n, hk)), 10);
                    shade += 0.10f * powf(sat(dot(n, hs)), 60);
                    rim = powf(1 - n.z, 1.7f) * (sat(x * 1.3f + 0.1f) + sat(-y - 0.2f) * 0.5f) * 1.35f + 0.10f * powf(1 - n.z, 2) * sat(-x);
                } else if (cap == CAP_METAL) {
                    // a studio: a bright sky with a softbox, a dark floor, a hard horizon
                    float r = 2 * n.z * n.y, rxv = 2 * n.z * n.x;
                    float sky = smooth((r + 0.46f) / 0.16f), up = sat(r);
                    shade = mix(0.04f + 0.42f * sat(-r - .5f) * 2, 0.30f + 0.44f * (1 - up) * (1 - 0.55f * fabsf(rxv)), sky);
                    float box = smooth((0.34f - fabsf(rxv + 0.52f)) / 0.10f) * smooth((0.36f - fabsf(r - 0.52f)) / 0.10f);
                    shade = mix(shade, 1.0f, box * 0.9f);
                    float strip = smooth((0.07f - fabsf(rxv - 0.72f)) / 0.05f) * smooth((r + 0.5f) / 0.3f);
                    shade = mix(shade, 0.92f, strip * 0.8f);
                    shade = mix(shade, 0.16f, fres * 0.5f);
                    rim = fres * sat(x + 0.3f) * 1.7f;
                } else if (cap == CAP_TOON) {
                    float l = sat((dot(n, key) + 0.30f) / 1.25f);
                    shade = l > 0.80f ? 0.86f : l > 0.48f ? 0.64f : l > 0.20f ? 0.40f : 0.20f;
                    if (n.z < 0.24f) shade = 0;               // the outline
                } else if (cap == CAP_PIXEL) {                // five paints
                    float l = sat((dot(n, key) + 0.35f) / 1.30f);
                    shade = l > 0.86f ? 0.90f : l > 0.60f ? 0.70f : l > 0.34f ? 0.52f : l > 0.14f ? 0.34f : 0.20f;
                } else if (cap == CAP_FLAT) {                 // paper: lit from the left, and from above
                    shade = n.y > 0.72f ? 0.86f : x < 0.16f ? 0.66f : 0.40f;
                } else if (cap == CAP_SOFT) {                 // marshmallow
                    shade = 0.44f + 0.34f * smooth(wrap) + 0.05f * n.y;
                    shade += 0.24f * powf(sat(dot(n, hk)), 24);
                    if (n.z < 0.30f) shade = 0;
                    rim = 0.35f * powf(1 - n.z, 2) * sat(x + 0.4f);
                } else if (cap == CAP_COMIC) {
                    float l = sat((dot(n, key) + 0.30f) / 1.25f);
                    shade = 0.12f + 0.80f * l;
                    if (n.z < 0.30f) shade = 0;
                } else {
                    shade = 0.20f + 0.80f * powf(1 - n.z, 1.3f) + 0.16f * sat(n.y) + 0.10f * sat(-n.x);
                    rim = fres * 0.8f;
                }
                caps_[j * CAP_N + i] = (uint16_t)((int)(sat(rim) * 224) << 8 | (int)(sat(shade) * 252));
            }
}

void ramp(Mat& m, uint32_t deep, uint32_t shade, uint32_t base, uint32_t light, uint32_t spec, uint32_t rim, float rim_k) {
    static const float at[5] = {0, 0.30f, 0.58f, 0.80f, 1};
    const uint32_t c[5] = {deep, shade, base, light, spec};
    for (int s = 0; s < 64; s++) {
        float t = s / 63.0f;
        int k = 0;
        while (k < 3 && t > at[k + 1]) k++;
        uint32_t col = lerp(c[k], c[k + 1], (t - at[k]) / (at[k + 1] - at[k]));
        for (int r = 0; r < 8; r++) {
            uint32_t o = 0;
            for (int b = 0; b < 24; b += 8) {
                int v = (int)((col >> b) & 255) + (int)(((rim >> b) & 255) * rim_k * r / 7);
                o |= (uint32_t)(v > 255 ? 255 : v) << b;
            }
            m.c[(r << 6) | s] = rgb(o);
        }
    }
}

// ---- a picture ----------------------------------------------------------------------------------

bool Scene::begin() {
    tv_ = (TV*)mem.big(sizeof(TV) * MAXTV);
    rt_ = (RT*)mem.big(sizeof(RT) * MAXRT);
    e_ = (E*)mem.big(sizeof(E) * MAXE);
    se_ = (E*)mem.big(sizeof(E) * MAXSE);
    sh_ = (Shape*)mem.big(sizeof(Shape) * MAXS);
    back_ = (uint32_t*)mem.fast(16 * 64 * 4);
    for (auto& z : z_) z = (uint16_t*)mem.fast(W * BH * 2);
    if (!tv_ || !rt_ || !e_ || !se_ || !sh_ || !back_ || !z_[0] || !z_[1]) return false;
    memset(back_, 0, 16 * 64 * 4);
    arc_ = (Arc*)mem.big(sizeof(Arc) * H * 2);
    if (!arc_) return false;
    // where the ring can be: worked out once
    int32_t n = 0;
    for (int pass = 0; pass < 2; pass++) {
        if (pass && !(rp_ = (uint16_t*)mem.big((size_t)n * 2))) return false;
        n = 0;
        for (int y = 0; y < H; y++)
            for (int side = 0; side < 2; side++) {
                Arc& arc = arc_[y * 2 + side];
                arc = {n, 0, 0};
                for (int x = side ? W / 2 : 0; x < (side ? W : W / 2); x++) {
                    float dx = x + 0.5f - W / 2.0f, dy = y + 0.5f - H / 2.0f, d = sqrtf(dx * dx + dy * dy);
                    if (d < RING_IN || d > W / 2.0f) continue;
                    if (!arc.n++) arc.x = (int16_t)x;
                    if (pass) {
                        float a = atan2f(dx, -dy) / (2 * KPI) * 512;
                        rp_[n] = (uint16_t)(((int)(a + 512) & 511) << 7 | (int)((d - RING_IN) * 4));
                    }
                    n++;
                }
            }
    }
    clear();
    return true;
}

void Scene::backdrop(float hx, float hy, float hr, uint32_t hc, float hk, float px, float py, float prx, float pry, uint32_t pc, float pk, uint32_t base, bool dots) {
    base_ = base ? (uint32_t)rgb(base) * 0x10001u : 0;
    hx_ = (int)hx & ~1, hy_ = (int)hy, hq_ = (int)(64 * 65536 / (hr * hr));
    px_ = (int)px & ~1, py_ = (int)py, pqx_ = (int)(64 * 65536 / (prx * prx)), pqy_ = (int)(64 * 65536 / (pry * pry)), pry_ = (int)pry;
    for (int which = 0; which < 2; which++)
        for (int i = 0; i < 64; i++) {
            float f = 1 - i / 64.0f, a = f * f * (which ? pk : hk);
            uint32_t c = which ? pc : hc;
            uint16_t v[16];
            for (int b = 0; b < 16; b++) {
                int o[3];
                static const uint8_t CLUSTER[16] = {12, 5, 6, 13, 4, 0, 1, 7, 11, 3, 2, 8, 15, 10, 9, 14};
                for (int k = 0; k < 3; k++) {
                    float q = ((c >> (16 - k * 8)) & 255) * a;
                    if (dots && !which) {                     // ink or no ink
                        q = a * 16 > CLUSTER[b] + 0.5f ? (float)((c >> (16 - k * 8)) & 255) : (float)((base >> (16 - k * 8)) & 255);
                        o[k] = (int)q;
                        continue;
                    }
                    if (base && !which) q = mix((float)((base >> (16 - k * 8)) & 255), (float)((c >> (16 - k * 8)) & 255), a);
                    if (q > 0.8f) q += ((BAYER[b] + 0.5f) / 16 - 0.5f) * (k == 1 ? 4 : 8);
                    o[k] = (int)clamp(q, 0, 255);
                }
                v[b] = rgb((uint32_t)(o[0] << 16 | o[1] << 8 | o[2]));
            }
            for (int b = 0; b < 8; b++) back_[(which * 8 + b) * 64 + i] = v[b * 2] | (uint32_t)v[b * 2 + 1] << 16;
        }
}

// The backdrop, two pixels at a time from the tables: quicker than fetching a stored one.
void Scene::behind(int y0, int y1, uint16_t* out) const {
    for (int y = y0; y <= y1; y++) {
        uint32_t* o = (uint32_t*)(out + (y - y0) * W);
        const int dy = y - hy_, ey = y - py_;
        const uint32_t *a = back_ + (y & 3) * 128, *b = a + 64;
        // how far the light reaches along this row
        const float w2 = 64 * 65536.0f / hq_ - dy * dy;
        int half = w2 > 0 ? (int)root(w2) & ~3 : 0, l = hx_ - half, r = hx_ + half;
        l = (l < 0 ? 0 : l) & ~3;
        r = r > W ? W : r;
        if (base_) for (int x = 0; x < W / 2; x++) o[x] = base_;
        else memset(o, 0, W * 2);
        const int ddx = l - hx_;
        int q = hq_ * (ddx * ddx + dy * dy), s = hq_ * (4 * ddx + 4), s2 = 8 * hq_;
        for (int x = l / 2; x + 1 < r / 2; x += 2) {
            o[x] = a[(unsigned)q >> 16 & 63];
            q += s; s += s2;
            o[x + 1] = b[(unsigned)q >> 16 & 63];
            q += s; s += s2;
        }
        if (ey <= -pry_ || ey >= pry_) continue;
        const uint32_t *c = back_ + 512 + (y & 3) * 128;
        const float p2 = (64 * 65536.0f - (float)pqy_ * ey * ey) / pqx_;
        half = p2 > 0 ? (int)root(p2) & ~3 : 0;
        l = px_ - half, r = px_ + half;
        l = l < 0 ? 0 : l & ~3;
        r = r > W ? W : r;
        const int pdx = l - px_;
        q = pqx_ * pdx * pdx + pqy_ * ey * ey;
        s = pqx_ * (4 * pdx + 4);
        s2 = 8 * pqx_;
        for (int x = l / 2; x < r / 2; x++, q += s, s += s2) {
            const uint32_t v = c[((x & 1) << 6) + ((unsigned)q >> 16 & 63)];
            if (v) o[x] = add((uint16_t)o[x], (uint16_t)v, 32) | (uint32_t)add((uint16_t)(o[x] >> 16), (uint16_t)(v >> 16), 32) << 16;
        }
    }
}

void Scene::clear() {
    ntv_ = nt_ = ne_ = ns_ = nse_ = nm_ = 0;
    memset(head_, 0xFF, sizeof head_);
    memset(shead_, 0xFF, sizeof shead_);
    memset(stail_, 0xFF, sizeof stail_);
    memset(seen, 255, sizeof seen);
    curved = ring_on = false;
    sh_a = 0;
    word = cap = nullptr;
    marks_n = 0;
    sp_ = sinf(pitch);
    cp_ = cosf(pitch);
}

V3 Scene::project(const V3& p) const {
    float y = p.y * cp_ - p.z * sp_, z = p.y * sp_ + p.z * cp_, k = scale * dist / (dist - z);
    return {cx + p.x * k, cy - y * k, z};
}

static inline float depth16(float z) { return clamp((z + 5.0f) * 6553.0f, 1, 65500); }
static inline int16_t s16(float v) { return (int16_t)(v < -32000 ? -32000 : v > 32000 ? 32000 : v); }

void Scene::draw(const Mesh& m, const Mat& mat, const Xf& x, V3 bend, float bend_y, bool clip, float wobble) {
    if (ntv_ + m.nv > MAXTV || nm_ >= MAXM) return;
    int mi = nm_;
    for (int i = 0; i < nm_; i++) if (mats_[i] == &mat) mi = i;
    if (mi == nm_) mats_[nm_++] = &mat;
    const Rot& r = x.r;
    bool even = x.s.x == x.s.y && x.s.y == x.s.z, bent = bend.x != 0 || bend.z != 0;
    float ix = 1 / x.s.x, iy = 1 / x.s.y, iz = 1 / x.s.z;
    TV* tv = tv_ + ntv_;
    const float sd = scale * dist;
    const float NS = (CAP_N / 2.0f - 1.0f) * 1024.0f, NO = CAP_N / 2.0f * 1024.0f - 512.0f;
    for (int i = 0; i < m.nv; i++) {
        const Vtx& v = m.v[i];
        V3 p(v.x * x.s.x, v.y * x.s.y, v.z * x.s.z);
        if (bent) { float h = v.y - bend_y; h *= h; p.x += bend.x * h; p.z += bend.z * h; }
        if (wobble > 0) {
            uint32_t q = hash((uint32_t)(int)(v.x * 97 + 500) * 31 + (uint32_t)(int)(v.y * 89 + 500) * 57 + (uint32_t)(int)(v.z * 83 + 500) + (uint32_t)(int)bend_y);
            p.x += ((q & 255) / 128.0f - 1) * wobble;
            p.y += (((q >> 8) & 255) / 128.0f - 1) * wobble;
        }
        p = r * p + x.t;
        V3 n(v.nx, v.ny, v.nz);
        if (!even) { n = {n.x * ix, n.y * iy, n.z * iz}; n = n * rsq(dot(n, n)); }
        n = r * n;
        float y = p.y * cp_ - p.z * sp_, z = p.y * sp_ + p.z * cp_, k = sd * rcp(dist - z);
        float ny = n.y * cp_ - n.z * sp_;
        TV& o = tv[i];
        o.x = s16((cx + p.x * k) * 16);
        o.y = s16((cy - y * k) * 16);
        o.z = (uint16_t)depth16(z);
        o.nx = (int16_t)((n.x * NS + NO) * 0.25f);
        o.ny = (int16_t)((ny * NS + NO) * 0.25f);
        o.u = s16(v.u * 4096);
        o.v = s16(v.v * 4096);
        o.ao = v.ao;
    }
    for (int i = 0; i < m.nt && nt_ < MAXRT; i++) {
        const Tri& t = m.t[i];
        const TV &a = tv[t.a], &b = tv[t.b], &c = tv[t.c];
        if ((b.x - a.x) * (c.y - a.y) - (b.y - a.y) * (c.x - a.x) >= 0) continue;      // its back
        int lo = a.y < b.y ? a.y : b.y, hi = a.y > b.y ? a.y : b.y, l = a.x < b.x ? a.x : b.x, r = a.x > b.x ? a.x : b.x;
        lo = c.y < lo ? c.y : lo;
        hi = c.y > hi ? c.y : hi;
        l = c.x < l ? c.x : l;
        r = c.x > r ? c.x : r;
        int y0 = (lo + 7) >> 4, y1 = ((hi + 7) >> 4) - 1;                               // the rows whose middles it covers
        if (y1 < y0 || y1 < 0 || y0 >= H || ((l + 7) >> 4) > ((r + 7) >> 4) - 1 || r < 0 || l >= W * 16) continue;
        y0 = y0 < 0 ? 0 : y0;
        y1 = y1 >= H ? H - 1 : y1;
        if (y1 < y0) continue;
        rt_[nt_] = {(uint16_t)(ntv_ + t.a), (uint16_t)(ntv_ + t.b), (uint16_t)(ntv_ + t.c), (uint8_t)mi, (uint8_t)(t.flag | (clip ? 0x80 : 0))};
        for (int k = y0 / BH; k <= y1 / BH && ne_ < MAXE; k++) {
            e_[ne_] = {(uint16_t)nt_, head_[k]};
            head_[k] = (uint16_t)ne_++;
        }
        nt_++;
    }
    ntv_ += m.nv;
}

void Scene::push(const Shape& s) {
    if (ns_ >= MAXS || s.a == 0) return;
    float lo = s.kind == 2 ? fminf(s.y0, s.y1) : s.y0, hi = s.kind == 2 ? fmaxf(s.y0, s.y1) : s.y0;
    int y0 = (int)floorf(lo - s.r - 1), y1 = (int)ceilf(hi + s.r + 1);
    if (y1 < 0 || y0 >= H) return;
    y0 = y0 < 0 ? 0 : y0;
    y1 = y1 >= H ? H - 1 : y1;
    sh_[ns_] = s;
    for (int k = y0 / BH; k <= y1 / BH && nse_ < MAXSE; k++) {
        se_[nse_] = {(uint16_t)ns_, 0xFFFF};
        if (stail_[k] == 0xFFFF) shead_[k] = (uint16_t)nse_;
        else se_[stail_[k]].next = (uint16_t)nse_;
        stail_[k] = (uint16_t)nse_++;
    }
    ns_++;
}
static uint8_t al(float a) { return (uint8_t)(sat(a) * 32 + 0.5f); }
void Scene::disc(float x, float y, float r, uint16_t c, float a, float z) { if (r > 0) push({0, x, y, 0, 0, r, z, c, al(a)}); }
void Scene::glow(float x, float y, float r, uint16_t c, float a, float z) { if (r > 1) push({1, x, y, 0, 0, r, z, c, al(a)}); }
void Scene::line(float x0, float y0, float x1, float y1, float w, uint16_t c, float a, float z) { push({2, x0, y0, x1, y1, w / 2, z, c, al(a)}); }
void Scene::line3(const V3& a, const V3& b, float w, uint16_t c, float alpha, bool on_top) {
    V3 p = project(a), q = project(b);
    line(p.x, p.y, q.x, q.y, w, c, alpha, on_top ? NEAR : (p.z + q.z) / 2);
}

void Scene::raster(const RT& t, int by0, int by1, uint16_t* out, uint16_t* zbuf) const {
    const TV *a = &tv_[t.a], *b = &tv_[t.b], *c = &tv_[t.c];
    const TV* s;
    if (b->y < a->y) { s = a; a = b; b = s; }
    if (c->y < b->y) { s = b; b = c; c = s; }
    if (b->y < a->y) { s = a; a = b; b = s; }
    const float P = 0.0625f;
    int y0 = (a->y + 7) >> 4, y1i = ((c->y + 7) >> 4) - 1;
    if (y0 < by0) y0 = by0;
    if (y1i > by1) y1i = by1;
    if (y0 > y1i) return;
    const float ax = a->x * P, ay = a->y * P, bx = b->x * P, by = b->y * P;
    float x1 = (b->x - a->x) * P, y1 = (b->y - a->y) * P, x2 = (c->x - a->x) * P, y2 = (c->y - a->y) * P;
    float area = x1 * y2 - x2 * y1;
    if (fabsf(area) < 1e-3f || y2 <= 0) return;
    float inv = rcp(area);
    const float ix = y2 * inv, iy = y1 * inv, jx = x1 * inv, jy = x2 * inv;
    #define GX(p, q) ((p) * ix - (q) * iy)
    #define GY(p, q) ((q) * jx - (p) * jy)
    const Mat& m = *mats_[t.mat];
    const bool face_px = (t.flag & T_FACE) && face, clip = t.flag & 0x80;
    float n1 = (float)((int)b->z - (int)a->z), n2 = (float)((int)c->z - (int)a->z);
    const float zx = GX(n1, n2), zy = GY(n1, n2);
    n1 = (float)(b->nx - a->nx), n2 = (float)(c->nx - a->nx);
    const float nxx = GX(n1, n2), nxy = GY(n1, n2);
    n1 = (float)(b->ny - a->ny), n2 = (float)(c->ny - a->ny);
    const float nyx = GX(n1, n2), nyy = GY(n1, n2);
    n1 = (float)(b->ao - a->ao), n2 = (float)(c->ao - a->ao);
    float aox = GX(n1, n2), aoy = GY(n1, n2), ux = 0, uy = 0, vx = 0, vy = 0;
    if (face_px) {
        const float Q = 1 / 4096.0f;
        n1 = (b->u - a->u) * Q, n2 = (c->u - a->u) * Q;
        ux = GX(n1, n2), uy = GY(n1, n2);
        n1 = (b->v - a->v) * Q, n2 = (c->v - a->v) * Q;
        vx = GX(n1, n2), vy = GY(n1, n2);
    }
    const float sl = x2 * rcp(y2), sa = y1 > 0 ? x1 * rcp(y1) : 0, y3 = (c->y - b->y) * P, sb = y3 > 0 ? (c->x - b->x) * P * rcp(y3) : 0;
    const uint16_t* cap = caps_;
    const int jit = m.toon ? 0 : 5;
    const bool ink = m.inked && (t.flag & T_BEVEL);
    const bool flat_ao = m.toon;                              // a drawing has no soft shadows
    if (flat_ao) aox = aoy = 0;
    const int32_t zxi = (int32_t)(zx * 256), nxi = (int32_t)(nxx * 4), nyi = (int32_t)(nyx * 4), aoi = (int32_t)(aox * 256);
    const bool bent = clip && curved;
    for (int y = y0; y <= y1i; y++) {
        if (cell > 1 && y % cell != (cell >> 1)) continue;
        const int vis = clip && !bent ? seen[y] : 255;
        if (!vis) continue;
        const float fy = y + 0.5f;
        float xa = ax + sl * (fy - ay), xb = fy < by ? ax + sa * (fy - ay) : bx + sb * (fy - by);
        if (xa > xb) { float q = xa; xa = xb; xb = q; }
        int l = (int)(xa + 1024) - 1024, r = (int)(xb + 1024) - 1024;                   // from the first pixel whose
        if (l + 0.5f < xa) l++;                                                          // middle is inside, to the last
        if (r + 0.5f >= xb) r--;
        if (l < 0) l = 0;
        if (r >= W) r = W - 1;
        if (l > r) continue;
        const float dx = l + 0.5f - ax, dy = fy - ay;
        int32_t z = (int32_t)((a->z + zx * dx + zy * dy) * 256), nx = (int32_t)((a->nx + nxx * dx + nxy * dy) * 4),
                ny = (int32_t)((a->ny + nyx * dx + nyy * dy) * 4), ao = flat_ao ? 255 * 256 : (int32_t)((a->ao + aox * dx + aoy * dy) * 256);
        uint16_t* o = out + (y - by0) * W + l;
        uint16_t* zb = zbuf + (y - by0) * W + l;
        const uint8_t* bay = BAYER + (y & 3) * 4;
        const bool dim = m.holo && (y & 3) == 0;
        // does this row of it reach the face?
        float u = 0, v = 0;
        bool fp = false;
        const Box* on[8];
        int ons = 0;
        if (face_px) {
            u = a->u * (1 / 4096.0f) + ux * dx + uy * dy;
            v = a->v * (1 / 4096.0f) + vx * dx + vy * dy;
            const float n = (float)(r - l), u1 = u + ux * n, v1 = v + vx * n;
            const float ul = least(u, u1), uh = most(u, u1), vl = least(v, v1), vh = most(v, v1);
            for (int k = 0; k < fboxes; k++) {
                const Box& q = fbox[k];
                if (uh > q.u0 && ul < q.u1 && vh > q.v0 && vl < q.v1) on[ons++] = &q;
            }
            fp = ons > 0;
        }
        const bool odd = fp || bent || vis < 255 || dim || m.dots;
        if (!odd) {
            // Nearly all of it. Depth is each pixel's own; the light is worked out for two at a
            // time, which at this glass's 350 pixels an inch cannot be told from one.
            const int32_t zx2 = zxi * 2, nx2 = nxi * 2, ny2 = nyi * 2, ao2 = aoi * 2;
            for (int x = l; x <= r; x += 2, o += 2, zb += 2, z += zx2, nx += nx2, ny += ny2, ao += ao2) {
                const int32_t z0 = z >> 8, z1 = (z + zxi) >> 8;
                const bool p = z0 > zb[0], q = x < r && z1 > zb[1];
                if (!p && !q) continue;
                uint16_t col;
                if (ink) col = m.ink;
                else {
                    const int d = bay[(x >> 1) & 3];
                    const int i = (nx + ((d << jit) & 1023)) >> 10, j = (ny + (((15 - d) << jit) & 1023)) >> 10;
                    const uint32_t mc = cap[(j < 0 ? 0 : j >= CAP_N ? CAP_N - 1 : j) * CAP_N + (i < 0 ? 0 : i >= CAP_N ? CAP_N - 1 : i)];
                    const int sh = (int)(((mc & 255) * (uint32_t)(ao >> 8)) >> 8) + (d >> 2);
                    col = m.c[((((mc >> 8) + (d << 1)) >> 5) << 6) | (sh >> 2)];
                }
                if (p) { zb[0] = (uint16_t)z0; o[0] = col; }
                if (q) { zb[1] = (uint16_t)z1; o[1] = col; }
            }
            continue;
        }
        for (int x = l; x <= r; x++, o++, zb++, z += zxi, nx += nxi, ny += nyi, ao += aoi, u += ux, v += vx) {
            const int32_t zz = z >> 8;
            if (zz <= *zb) continue;
            if (bent) {
                float q = (x + 0.5f - curve_x) * curve_i;
                q = 1 - q * q;
                int k = y - (q > 0 ? (int)(root(q) * curve_k) : 0);
                if (!seen[k < 0 ? 0 : k]) continue;
            }
            if (vis < 255 && (int)(hash((uint32_t)(x >> 1) * 131 + (uint32_t)(y >> 1) * 7919) & 255) >= vis) continue;
            *zb = (uint16_t)zz;
            const int d = bay[x & 3];
            const int i = (nx + ((d << jit) & 1023)) >> 10, j = (ny + (((15 - d) << jit) & 1023)) >> 10;
            const uint32_t mc = cap[(j < 0 ? 0 : j >= CAP_N ? CAP_N - 1 : j) * CAP_N + (i < 0 ? 0 : i >= CAP_N ? CAP_N - 1 : i)];
            const int sh = (int)(((mc & 255) * (uint32_t)(ao >> 8)) >> 8) + (d >> 2);
            uint16_t col = ink ? m.ink : m.c[((((mc >> 8) + (d << 1)) >> 5) << 6) | (sh >> 2)];
            if (m.dots && !ink && sh > 4) {                   // a screen of dots, on the slant
                static const uint8_t SCREEN[64] = {60, 52, 36, 28, 28, 36, 52, 60, 52, 32, 16, 10, 10, 16, 32, 52, 36, 16, 6, 2, 2, 6, 16, 36, 28, 10, 2, 0, 0, 2, 10, 28,
                                                   28, 10, 2, 0, 0, 2, 10, 28, 36, 16, 6, 2, 2, 6, 16, 36, 52, 32, 16, 10, 10, 16, 32, 52, 60, 52, 36, 28, 28, 36, 52, 60};
                const int lit = sh >> 2;                      // to 63
                if (lit < 40 && SCREEN[((x + y) & 7) * 8 + ((x - y) & 7)] < (40 - lit) * 3 / 2) col = m.dot_c;
            }
            for (int k = 0; k < ons; k++)
                if (u > on[k]->u0 && u < on[k]->u1 && v > on[k]->v0 && v < on[k]->v1) { col = face->at(u, v, col); break; }
            if (dim) col = (uint16_t)((col >> 1) & 0x7BEF);
            *o = col;
        }
    }
    #undef GX
    #undef GY
}

void Scene::shape(const Shape& s, int by0, int by1, uint16_t* out, const uint16_t* zbuf) const {
    float lo = s.kind == 2 ? least(s.y0, s.y1) : s.y0, hi = s.kind == 2 ? most(s.y0, s.y1) : s.y0;
    int y0 = (int)(lo - s.r - 1 + 1024) - 1024, y1 = (int)(hi + s.r + 2 + 1024) - 1024;
    y0 = y0 < by0 ? by0 : y0;
    y1 = y1 > by1 ? by1 : y1;
    uint16_t zmin = s.z >= NEAR ? 65535 : (uint16_t)depth16(s.z);
    float ex = s.x1 - s.x0, ey = s.y1 - s.y0, l2 = ex * ex + ey * ey, il = l2 > 1e-6f ? rcp(l2) : 0, rr = rcp(s.r * s.r), iey = fabsf(ey) > 1e-3f ? rcp(ey) : 0, R = s.r + 0.5f, Ri = s.r - 0.5f;
    for (int y = y0; y <= y1; y++) {
        if (cell > 1 && y % cell != (cell >> 1)) continue;
        float fy = y + 0.5f, xa, xb;
        if (s.kind == 2) {
            // the piece of the line near this row
            float t0 = 0, t1 = 1;
            if (fabsf(ey) > 1e-3f) {
                float ta = (fy - R - s.y0) * iey, tb = (fy + R - s.y0) * iey;
                t0 = clamp(least(ta, tb), 0, 1);
                t1 = clamp(most(ta, tb), 0, 1);
            }
            float pa = s.x0 + ex * t0, pb = s.x0 + ex * t1;
            xa = least(pa, pb) - R;
            xb = most(pa, pb) + R;
        } else {
            float dy = fy - s.y0, w = R * R - dy * dy;
            if (w <= 0) continue;
            w = root(w) + 0.5f;
            xa = s.x0 - w;
            xb = s.x0 + w;
        }
        int l = (int)(xa + 1024) - 1024, r = (int)(xb + 1 + 1024) - 1024;
        l = l < 0 ? 0 : l;
        r = r >= W ? W - 1 : r;
        uint16_t* o = out + (y - by0) * W;
        const uint16_t* zb = zbuf + (y - by0) * W;
        const uint8_t* bay = BAYER + (y & 3) * 4;
        for (int x = l; x <= r; x++) {
            if (zb[x] > zmin) continue;
            float px = x + 0.5f - s.x0, py = fy - s.y0;
            if (s.kind == 1) {
                float f = 1 - (px * px + py * py) * rr;
                if (f <= 0) continue;
                int a = (int)(f * f * s.a + bay[x & 3] * 0.0625f);
                if (a) o[x] = add(o[x], s.c, a);
                continue;
            }
            if (s.kind == 2) {
                float t = clamp((px * ex + py * ey) * il, 0, 1);
                px -= ex * t;
                py -= ey * t;
            }
            float d2 = px * px + py * py;
            if (d2 >= R * R) continue;
            int a = s.a;
            if (Ri <= 0 || d2 > Ri * Ri) a = (int)((R - root(d2)) * a * (Ri < 0 ? 2 * s.r : 1));
            if (a > 0) o[x] = blend(o[x], s.c, a > 32 ? 32 : a);
        }
    }
}

void Scene::finish() {
    curve_i = 1 / curve_r;
    if (!ring_on) return;
    for (int i = 0; i < 512; i++) {                           // the ring's 128 steps, eased between
        int k = i >> 2, n = (k + 1) & 127, f = i & 3;
        ra_[i] = (uint8_t)((ring_a[k] * (4 - f) + ring_a[n] * f) >> 2);
        float half = ring_w * 4 + (ring_d[k] * (4 - f) + ring_d[n] * f) * 0.25f;
        rd_[i] = (uint8_t)(half > 120 ? 120 : half);
    }
}

void Scene::ring(int y0, int y1, uint16_t* out) const {
    const int mid = (int)((ring_r - RING_IN) * 4);
    for (int y = y0; y <= y1; y++)
        for (int side = 0; side < 2; side++) {
            const Arc arc = arc_[y * 2 + side];
            uint16_t* o = out + (y - y0) * W + arc.x;
            const uint16_t* p = rp_ + arc.at;
            for (int n = arc.n; n > 0; n--, o++, p++) {
                const int k = *p >> 7, a = ra_[k];
                if (!a) continue;
                int d = (*p & 127) - mid;
                d = rd_[k] + 2 - (d < 0 ? -d : d);            // quarters of a pixel inside its edge
                if (d > 0) *o = blend(*o, ring_c[k >> 2], d >= 4 ? a : (a * d) >> 2);
            }
        }
}

// The picture again in squares, or in characters: each takes the colour at its middle.
void Scene::coarse(int y0, int n, uint16_t* out) const {
    if (ascii) {                                              // 8 x 12 characters, by how bright they are
        static const uint8_t GLYPH[10][12] = {
            {0}, {0, 0, 0, 0, 0, 0, 0, 0, 0x18, 0x18, 0, 0}, {0, 0, 0, 0x18, 0x18, 0, 0, 0, 0x18, 0x18, 0, 0}, {0, 0, 0, 0, 0, 0x7E, 0x7E, 0, 0, 0, 0, 0},
            {0, 0, 0, 0x7E, 0x7E, 0, 0, 0x7E, 0x7E, 0, 0, 0}, {0, 0, 0x18, 0x18, 0x7E, 0x7E, 0x18, 0x18, 0, 0, 0, 0}, {0, 0x5A, 0x3C, 0x3C, 0x7E, 0x7E, 0x3C, 0x3C, 0x5A, 0, 0, 0},
            {0, 0x24, 0x24, 0x7E, 0x7E, 0x24, 0x24, 0x7E, 0x7E, 0x24, 0x24, 0}, {0, 0x62, 0x66, 0x0C, 0x0C, 0x18, 0x18, 0x30, 0x30, 0x66, 0x46, 0}, {0, 0x3C, 0x66, 0x66, 0x6E, 0x6E, 0x6E, 0x6E, 0x60, 0x62, 0x3C, 0}};
        for (int x = (W % 8) / 2; x + 8 <= W; x += 8) {
            uint16_t c = 0;
            int lum = 0;
            for (int k = 0; k < 4 && n == BH; k++) {          // the brightest of four places: thin things show
                uint16_t q = out[(3 + (k >> 1) * 5) * W + x + 2 + (k & 1) * 4];
                int l = (q >> 11) * 2 + ((q >> 5) & 63) * 2 + (q & 31);
                lum += l;
                if (l >= (c >> 11) * 2 + ((c >> 5) & 63) * 2 + (c & 31)) c = q;
            }
            lum = lum / 4;                                    // of 251
            lum = lum < 10 ? 0 : lum > 190 ? 9 : 1 + (lum - 10) * 8 / 180;
            // a character is mostly gaps: its colour makes up for it
            int r = (c >> 11) + 8, g = ((c >> 5) & 63) + 16, bl = (c & 31) + 8;
            c = (uint16_t)((r > 31 ? 31 : r) << 11 | (g > 63 ? 63 : g) << 5 | (bl > 31 ? 31 : bl));
            for (int y = 0; y < n; y++) {
                uint8_t bits = lum ? GLYPH[lum][y] : 0;
                uint16_t* o = out + y * W + x;
                for (int k = 0; k < 8; k++) o[k] = bits & (0x80 >> k) ? c : 0;
            }
        }
        for (int y = 0; y < n; y++) { out[y * W] = 0; out[y * W + W - 1] = 0; }
        return;
    }
    const int h = cell >> 1;
    for (int cy = 0; cy < n; cy += cell) {
        const int m = cy + h < n ? cy + h : n - 1;
        uint16_t* row = out + m * W;
        for (int x = 0; x < W; x += cell) {
            uint16_t c = row[x + h < W ? x + h : W - 1];
            for (int k = x; k < x + cell && k < W; k++) row[k] = c;
        }
        for (int y = cy; y < cy + cell && y < n; y++)
            if (y != m) memcpy(out + y * W, row, W * 2);
    }
    (void)y0;
}

static void mask(uint16_t* out, int y0, int y1, const uint8_t* m, int mx, int my, int mw, int mh, uint16_t c, int a) {
    const int stride = (mw + 7) / 8;
    for (int y = my > y0 ? my : y0; y <= y1 && y < my + mh; y++) {
        const uint8_t* r = m + (y - my) * stride;
        uint16_t* o = out + (y - y0) * W + mx;
        for (int x = 0; x < mw; x++)
            if ((r[x >> 3] & (0x80 >> (x & 7))) && mx + x >= 0 && mx + x < W) o[x] = blend(o[x], c, a);
    }
}

void quarter(uint16_t* px, uint16_t* spare, int n) {
    memcpy(spare, px, n * W * 2);
    // two rows of the new picture at a time, made of pairs; n and W are even
    for (int row = 0; row < W; row += 2) {
        const uint32_t* s = (const uint32_t*)(spare + (n - 1) * W + row);
        uint32_t *a = (uint32_t*)(px + row * n), *b = (uint32_t*)(px + (row + 1) * n);
        for (int c = 0; c < n; c += 2, s -= W) {
            const uint32_t p = *s, q = *(const uint32_t*)((const uint16_t*)s - W);
            const uint32_t u = (p & 0xFFFF) | (q << 16), v = (p >> 16) | (q & 0xFFFF0000u);
            *a++ = ((u & 0x00FF00FF) << 8) | ((u >> 8) & 0x00FF00FF);
            *b++ = ((v & 0x00FF00FF) << 8) | ((v >> 8) & 0x00FF00FF);
        }
    }
}

void Scene::band(int b, uint16_t* out, int who) {
    uint16_t* z = z_[who & 1];
    const bool timed = mem.clock && who == 0;
    uint32_t t0 = timed ? mem.clock() : 0, t1;
    auto lap = [&](int k) { if (timed) { t1 = mem.clock(); spent[k] += t1 - t0; t0 = t1; } };
    int y0 = b * BH, n = band_rows(b), y1 = y0 + n - 1;
    behind(y0, y1, out);
    memset(z, 0, (size_t)W * n * 2);
    if (sh_a > 0 && sh_rx > 1 && sh_ry > 1)
        for (int y = y0; y <= y1; y++) {
            float dy = (y + 0.5f - sh_y) / sh_ry, w = 1 - dy * dy;
            if (w <= 0) continue;
            int l = (int)(sh_x - sh_rx), r = (int)(sh_x + sh_rx);
            l = l < 0 ? 0 : l;
            r = r >= W ? W - 1 : r;
            uint16_t* o = out + (y - y0) * W;
            for (int x = l; x <= r; x++) {
                float dx = (x + 0.5f - sh_x) / sh_rx, f = w - dx * dx;
                if (f > 0) o[x] = blend(o[x], 0, (int)(sh_a * 32 * (f > 0.5f ? 1 : f * 2) + BAYER[(y & 3) * 4 + (x & 3)] * 0.0625f));
            }
        }
    lap(0);
    for (uint16_t e = head_[b]; e != 0xFFFF; e = e_[e].next) raster(rt_[e_[e].i], y0, y1, out, z);
    lap(1);
    for (uint16_t e = shead_[b]; e != 0xFFFF; e = se_[e].next) shape(sh_[se_[e].i], y0, y1, out, z);
    lap(2);
    if (ring_on) ring(y0, y1, out);
    lap(3);
    if (cell > 1 || ascii) coarse(y0, n, out);
    if (word) {
        for (int k = 0; k < 4; k++) mask(out, y0, y1, word, word_x + (k & 1 ? 3 : -2), word_y + (k & 2 ? 3 : -2), word_w, word_h, word_e, 32);
        mask(out, y0, y1, word, word_x, word_y, word_w, word_h, word_c, 32);
    }
    for (int i = 0; i < marks_n; i++) {
        const Mark& k = marks[i];
        if (k.m) { mask(out, y0, y1, k.m, k.x, k.y, k.w, k.h, k.c, (int)(k.a * 32)); continue; }
        for (int y = k.y > y0 ? k.y : y0; y <= y1 && y < k.y + k.h; y++)
            for (int x = k.x; x < k.x + k.w; x++) { uint16_t& o = out[(y - y0) * W + x]; o = blend(o, k.c, (int)(k.a * 32)); }
    }
    if (cap) mask(out, y0, y1, cap, cap_x, cap_y, cap_w, cap_h, cap_c, (int)(cap_a * 32));
}

}  // namespace r3
