// A small software 3D renderer for a round 466x466 screen: meshes with smooth normals, a depth
// buffer, matcap shading into palettes, and antialiased 2D shapes that can sit behind or in
// front of the solids. It draws in bands of 12 rows, so the colour and depth being worked on stay
// in fast internal memory and a finished band can go to the panel while the next is drawn.
//
// Bands do not touch each other's memory: two processors can each draw their own.
//
// Plain C++: no Arduino in it, so the same code draws on a computer (scripts/r3d_preview.cpp).
#pragma once
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <cstring>

namespace r3 {

constexpr int W = 466, H = 466, BH = 12, BANDS = (H + BH - 1) / BH;
constexpr float KPI = 3.14159265f;

struct V3 {
    float x = 0, y = 0, z = 0;
    V3() {}
    V3(float a, float b, float c) : x(a), y(b), z(c) {}
    V3 operator+(const V3& o) const { return {x + o.x, y + o.y, z + o.z}; }
    V3 operator-(const V3& o) const { return {x - o.x, y - o.y, z - o.z}; }
    V3 operator*(float k) const { return {x * k, y * k, z * k}; }
};
inline float dot(const V3& a, const V3& b) { return a.x * b.x + a.y * b.y + a.z * b.z; }
inline V3 cross(const V3& a, const V3& b) { return {a.y * b.z - a.z * b.y, a.z * b.x - a.x * b.z, a.x * b.y - a.y * b.x}; }
inline V3 norm(const V3& a) { float l = sqrtf(dot(a, a)); return l > 1e-6f ? a * (1.0f / l) : V3(0, 1, 0); }
inline V3 mix(const V3& a, const V3& b, float t) { return a + (b - a) * t; }
inline float mix(float a, float b, float t) { return a + (b - a) * t; }
inline float clamp(float v, float a, float b) { return v < a ? a : v > b ? b : v; }
inline float sat(float v) { return clamp(v, 0, 1); }
inline float smooth(float t) { t = sat(t); return t * t * (3 - 2 * t); }
inline float fract(float v) { return v - floorf(v); }
// Square roots, to about one part in a thousand: this chip has none worth waiting for.
inline float rsq(float x) {
    union { float f; uint32_t i; } u{x};
    u.i = 0x5f375a86 - (u.i >> 1);
    return u.f * (1.5f - 0.5f * x * u.f * u.f);
}
inline float root(float x) { return x > 1e-12f ? x * rsq(x) : 0; }
// And one over: the library's divide is a call of a hundred steps.
inline float rcp(float x) { float r = rsq(x < 0 ? -x : x); r *= r; r *= 2 - r * (x < 0 ? -x : x); return x < 0 ? -r : r; }
inline float least(float a, float b) { return a < b ? a : b; }
inline float most(float a, float b) { return a > b ? a : b; }
inline uint32_t hash(uint32_t n) { n *= 2654435761u; n ^= n >> 13; n *= 0x5bd1e995u; return n ^ (n >> 15); }

// A turn: rows of a 3x3.
struct Rot {
    float m[9] = {1, 0, 0, 0, 1, 0, 0, 0, 1};
    V3 operator*(const V3& p) const {
        return {m[0] * p.x + m[1] * p.y + m[2] * p.z, m[3] * p.x + m[4] * p.y + m[5] * p.z, m[6] * p.x + m[7] * p.y + m[8] * p.z};
    }
    Rot operator*(const Rot& b) const;
};
Rot rx(float a);
Rot ry(float a);
Rot rz(float a);

struct Xf {                     // p -> r * (s * p) + t
    Rot r;
    V3 s{1, 1, 1}, t;
};

struct Vtx { float x, y, z, nx, ny, nz, u, v; uint8_t ao; };
enum : uint8_t { T_BEVEL = 1, T_FACE = 2 };
struct Tri { uint16_t a, b, c; uint8_t flag; };
struct Mesh {
    Vtx* v = nullptr;
    Tri* t = nullptr;
    int nv = 0, nt = 0;
};

struct Alloc {
    void* (*fast)(size_t);       // internal memory
    void* (*big)(size_t);        // may be slow
    uint32_t (*clock)();         // microseconds, or null: times what band() does, in Scene::spent
};
extern Alloc mem;
// A band of n rows turned a quarter clockwise: W rows of n, and each pixel's high byte first, as
// the glass wants them. spare holds a band.
void quarter(uint16_t* px, uint16_t* spare, int n);

// ---- building meshes ----
struct Builder {
    static const int MAXV = 6000, MAXT = 9000;
    Vtx* v;
    Tri* t;
    int nv = 0, nt = 0;
    Builder();
    ~Builder();
    int vert(const V3& p, const V3& n, float ao = 1, float u = 0, float w = 0);
    void tri(int a, int b, int c, uint8_t flag = 0);
    void quad(int a, int b, int c, int d, uint8_t flag = 0) { tri(a, b, c, flag); tri(a, c, d, flag); }
    struct P { float r, y, ao; };
    // A profile (radius, height) turned round y. Corners sharper than about 30 degrees get a bevel;
    // others are smooth. Between the heights fy0 and fy1, in front, the surface carries the
    // face's own coordinates: u along the surface from the middle, v the height.
    void lathe(const P* p, int n, int segs, float bevel, float fy0 = 9, float fy1 = 9, float fr = 1);
    // A box with rounded edges, and the same bent round y: x runs along an arc of radius r0.
    void box(const V3& h, float b, const V3& at = V3(), const Rot& rot = Rot(), int nx = 1);
    // Cubes of a size wherever inside() says so, only their sides that show; those facing the
    // front between fy0 and fy1 carry the face.
    void cubes(const V3& lo, const V3& hi, float size, bool (*inside)(const V3&, void*), void* ctx, float fy0 = 9, float fy1 = 9);
    void facet();                                              // every triangle its own flat face
    void arcbox(float a0, float a1, float r0, float r1, float y0, float y1, float b, int nx, float ao_in);
    void ball(const V3& at, const V3& r, int seg, int ring);
    void torus(float R, float r, int seg, int ring, float a0 = 0, float a1 = 2 * KPI);
    Mesh done();
};

// ---- shading ----
// A material: what a shade (0 to 63) with 0 to 7 parts of rim light comes out as.
struct Mat {
    uint16_t c[512];
    bool toon = false;
    uint8_t dots = 0;            // printed: shades below the light one are dots of the darker ink
    uint16_t dot_c = 0;
    uint16_t ink = 0;            // bevels are drawn in it when inked
    bool inked = false, holo = false;
};
inline uint16_t rgb(uint32_t c) { return (uint16_t)(((c >> 8) & 0xF800) | ((c >> 5) & 0x07E0) | ((c >> 3) & 0x001F)); }
uint32_t lerp(uint32_t a, uint32_t b, float t);
enum { CAP_SATIN, CAP_METAL, CAP_TOON, CAP_HOLO, CAP_FLAT, CAP_SOFT, CAP_COMIC, CAP_PIXEL };
void make_cap(int cap);          // how everything is lit from now on
void ramp(Mat& m, uint32_t deep, uint32_t shade, uint32_t base, uint32_t light, uint32_t spec, uint32_t rim, float rim_k);

inline uint16_t blend(uint16_t bg, uint16_t fg, int a) {      // a: 0 to 32
    uint32_t b = (bg | ((uint32_t)bg << 16)) & 0x07E0F81F, f = (fg | ((uint32_t)fg << 16)) & 0x07E0F81F;
    b = (b + (((f - b) * (uint32_t)a) >> 5)) & 0x07E0F81F;
    return (uint16_t)(b | (b >> 16));
}
inline uint16_t add(uint16_t bg, uint16_t fg, int a) {        // a: 0 to 32, light on light
    int r = (bg >> 11) + (((fg >> 11) * a) >> 5), g = ((bg >> 5) & 63) + ((((fg >> 5) & 63) * a) >> 5), b = (bg & 31) + (((fg & 31) * a) >> 5);
    return (uint16_t)(((r > 31 ? 31 : r) << 11) | ((g > 63 ? 63 : g) << 5) | (b > 31 ? 31 : b));
}
extern const uint8_t BAYER[16];                                // 0 to 15

// ---- a picture ----
struct FacePainter {                                           // what the face is, at u, v of its surface
    virtual uint16_t at(float u, float v, uint16_t skin) = 0;
    virtual ~FacePainter() {}
};

class Scene {
public:
    bool begin();
    // The camera: how far it looks down, pixels a unit, and where the origin lands.
    float pitch = 0.2f, scale = 85, dist = 10, cx = W / 2.0f, cy = H / 2.0f;
    // What is behind everything: black, a round light at hx, hy and a pool of it on the floor.
    void backdrop(float hx, float hy, float hr, uint32_t hc, float hk, float px, float py, float prx, float pry, uint32_t pc, float pk, uint32_t base = 0, bool dots = false);
    FacePainter* face = nullptr;
    // Where on the face anything is: boxes in u, v. The skin between them is not asked about.
    struct Box { float u0, u1, v0, v1; } fbox[8];
    int fboxes = 0;
    // The whole picture made of something coarser: squares of so many pixels, or characters.
    int cell = 1;                                              // 1, 2, 3 or 6
    bool ascii = false;
    uint8_t seen[H];                                           // solids per row: 255 all, 0 none, between: a scatter
    bool curved = false;                                       // seen follows a level ring round him: a
    float curve_x = 0, curve_r = 1, curve_k = 0, curve_i = 1;               // column's rows are lower by the ring's front

    void clear();
    void draw(const Mesh& m, const Mat& mat, const Xf& x, V3 bend = V3(), float bend_y = 0, bool clip = true, float wobble = 0);
    V3 project(const V3& p) const;                             // x, y in pixels; z as depth

    // A soft shadow on what is behind: an ellipse, in pixels.
    float sh_x = 0, sh_y = 0, sh_rx = 0, sh_ry = 0, sh_a = 0;

    // Shapes, in pixels. z: a depth from project() they are hidden behind solids by; NEAR: on top.
    static constexpr float NEAR = 99;
    void disc(float x, float y, float r, uint16_t c, float a = 1, float z = NEAR);
    void glow(float x, float y, float r, uint16_t c, float a = 1, float z = NEAR);
    void line(float x0, float y0, float x1, float y1, float w, uint16_t c, float a = 1, float z = NEAR);
    void line3(const V3& a, const V3& b, float w, uint16_t c, float al = 1, bool on_top = false);
    // The ring round the glass: how bright (0 to 32) and how thick it is, by 128ths of the circle
    // from the top, clockwise.
    float ring_r = 222, ring_w = 3;                            // the middle of it, and half its width
    uint8_t ring_a[128], ring_d[128];                          // d: that much wider either side, in quarters of a pixel
    uint16_t ring_c[128];
    bool ring_on = false;
    // A caption: a mask of bits (as GFXcanvas1 keeps them), its top left at x, y.
    const uint8_t* cap = nullptr;
    int cap_x = 0, cap_y = 0, cap_w = 0, cap_h = 0;
    uint16_t cap_c = 0;
    float cap_a = 1;
    // Small marks over the picture: a mask, or with none a plain box.
    struct Mark { const uint8_t* m; int x, y, w, h; uint16_t c; float a; } marks[4];
    int marks_n = 0;
    // And a word, the same way, with a dark edge.
    const uint8_t* word = nullptr;
    int word_x = 0, word_y = 0, word_w = 0, word_h = 0;
    uint16_t word_c = 0, word_e = 0;

    void finish();                                             // after the last draw, before the bands
    int band_rows(int b) const { return b == BANDS - 1 ? H - b * BH : BH; }
    // W x band_rows(b) pixels, native byte order. who: 0 or 1, whose depth buffer to use.
    void band(int b, uint16_t* out, int who = 0);
    int tris() const { return nt_; }
    int verts() const { return ntv_; }
    uint32_t spent[4] = {0, 0, 0, 0};                          // behind, solids, shapes, the rest: summed by who 0

private:
    struct TV { int16_t x, y; uint16_t z; int16_t nx, ny, u, v; uint8_t ao; };     // 16ths of a pixel; u, v in 4096ths
    struct RT { uint16_t a, b, c; uint8_t mat, flag; };
    struct Shape { uint8_t kind; float x0, y0, x1, y1, r, z; uint16_t c; uint8_t a; };
    static const int MAXTV = 9000, MAXRT = 8000, MAXE = 16000, MAXS = 700, MAXSE = 3000, MAXM = 24;
    void raster(const RT& t, int y0, int y1, uint16_t* out, uint16_t* z) const;
    void shape(const Shape& s, int y0, int y1, uint16_t* out, const uint16_t* z) const;
    void behind(int y0, int y1, uint16_t* out) const;
    void ring(int y0, int y1, uint16_t* out) const;
    void coarse(int y0, int n, uint16_t* out) const;
    void push(const Shape& s);
    TV* tv_ = nullptr;
    RT* rt_ = nullptr;
    struct E { uint16_t i; uint16_t next; } *e_ = nullptr, *se_ = nullptr;
    Shape* sh_ = nullptr;
    uint16_t head_[BANDS], shead_[BANDS], stail_[BANDS];
    int ntv_ = 0, nt_ = 0, ne_ = 0, ns_ = 0, nse_ = 0, nm_ = 0;
    const Mat* mats_[MAXM];
    uint16_t* z_[2] = {nullptr, nullptr};
    // the backdrop: 64 steps of each light, by row and pair of pixels, and where they are
    uint32_t* back_ = nullptr;
    uint32_t base_ = 0;                                        // the ground all over, two pixels of it
    int hx_ = 0, hy_ = 0, hq_ = 1, px_ = 0, py_ = 0, pqx_ = 1, pqy_ = 1, pry_ = 0;
    // the ring: for each pixel it can touch, how far round (512ths) and how far out (quarters)
    uint16_t* rp_ = nullptr;
    struct Arc { int32_t at; int16_t x, n; } *arc_ = nullptr;  // each row's two pieces of it
    uint8_t ra_[512], rd_[512];
    float sp_ = 0, cp_ = 1;
};

}  // namespace r3
