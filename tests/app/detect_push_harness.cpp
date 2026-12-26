// Drives the gateway's own Detect delivery code (patch 0007) without Weave.
// tests/app/test_detect_patch.py puts the code from the patched source at the two marks.
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <deque>
#include <map>
#include <set>
#include <string>
#include <sys/stat.h>
#include <vector>

typedef int WEAVE_ERROR;
static const int WEAVE_NO_ERROR = 0, WEAVE_ERROR_NO_MEMORY = 1;
static const uint32_t kWeaveProfile_WDM = 0xbU;
static const uint8_t kWeaveEncryptionType_None = 0;
static const uint64_t kWdmEndpointId = 3;
typedef int InterfaceId;
static const int INET_NULL_INTERFACEID = 0;
struct IPAddress { static IPAddress Any; };
IPAddress IPAddress::Any;
struct WdmPacketRecord {};
struct IPPacketInfo {};
struct WeaveMessageInfo {};
struct PacketBuffer
{
    std::vector<uint8_t> data;
    static PacketBuffer *New() { return new PacketBuffer(); }
    static void Free(PacketBuffer *b) { delete b; }
    size_t DataLength() const { return data.size(); }
    const uint8_t *Start() const { return data.data(); }
};
namespace LittleEndian {
static uint32_t Get32(const uint8_t *p) { return p[0] | p[1] << 8 | p[2] << 16 | uint32_t(p[3]) << 24; }
static uint16_t Get16(const uint8_t *p) { return uint16_t(p[0] | p[1] << 8); }
}
struct ExchangeContext
{
    enum { kSendFlag_RequestAck = 1, kSendFlag_ExpectResponse = 2 };
    void *AppState = NULL;
    uint16_t KeyId = 0;
    uint8_t EncryptionType = 0;
    uint32_t ResponseTimeout = 0;
    bool open = true;
    void (*OnMessageReceived)(ExchangeContext *, const IPPacketInfo *, const WeaveMessageInfo *, uint32_t, uint8_t,
                              PacketBuffer *) = NULL;
    void (*OnResponseTimeout)(ExchangeContext *) = NULL;
    void Close() { assert(open); open = false; }
    WEAVE_ERROR SendMessage(uint32_t, uint8_t, PacketBuffer *, uint16_t);
};
struct Sent { ExchangeContext *ec; int part; uint64_t version; };
static std::vector<Sent> gSent;
static int gLastPart = -1;
static uint64_t gLastVersion = 0;
WEAVE_ERROR ExchangeContext::SendMessage(uint32_t, uint8_t, PacketBuffer *b, uint16_t)
{
    PacketBuffer::Free(b);
    gSent.push_back(Sent{ this, gLastPart, gLastVersion });
    return WEAVE_NO_ERROR;
}
static struct {
    ExchangeContext *NewContext(uint64_t, IPAddress, uint16_t, InterfaceId, void *state)
    {
        ExchangeContext *ec = new ExchangeContext();
        ec->AppState = state;
        return ec;
    }
} ExchangeMgr;
static struct { uint64_t LocalNodeId = 0; } FabricState;
struct GuardSettingsConfig { bool valid = false; uint64_t version = 0; };
struct SettingsFileStamp
{
    long v = -1;
    bool operator!=(const SettingsFileStamp &o) const { return v != o.v; }
};
static long gFile = 0;  // the settings file is just its version
static SettingsFileStamp StampFromStat(const struct stat &) { SettingsFileStamp s; s.v = gFile; return s; }
static std::string GetDetectSettingsPath() { return "/"; }
static bool LoadGuardSettings(const std::string &, GuardSettingsConfig &c, SettingsFileStamp *s = NULL)
{
    c.valid = true;
    c.version = uint64_t(gFile);
    if (s)
        s->v = gFile;
    return true;
}
//@STATE@
static std::map<uint64_t, DetectWdmState> gDetects;
static std::set<uint64_t> gDynamicDetectIds;
static SettingsFileStamp gLastDetectSettingsStamp;
static uint64_t gDetectDataVersion = 1ULL;
static void SyncDynamicDetectsFromConfig(const GuardSettingsConfig &) {}
static void WriteDetectsWdmStateJson() {}
static WEAVE_ERROR BuildDetectSettingsNotification(PacketBuffer *, uint64_t, uint64_t, const GuardSettingsConfig &cfg,
                                                   uint64_t ver, size_t &n, int part)
{
    assert(ver >= cfg.version);
    n = 1;
    gLastPart = part;
    gLastVersion = cfg.version;
    return WEAVE_NO_ERROR;
}
//@DELIVERY@

static void Answer(const Sent &s, uint16_t code)
{
    PacketBuffer *b = PacketBuffer::New();
    b->data = { 0, 0, 0, 0, uint8_t(code), uint8_t(code >> 8) };
    s.ec->OnMessageReceived(s.ec, NULL, NULL, 0U, 1U, b);
}

#define CHECK(x) do { if (!(x)) { fprintf(stderr, "line %d: %s\n", __LINE__, #x); return 1; } } while (0)

int main()
{
    DetectWdmState &d = gDetects[7];
    d.nodeId = 7;

    // Not connected: remembered, and nothing is sent.
    gFile = 100;
    CheckDetectSettingsFile();
    CHECK(gSent.empty() && d.pendingSettingsPush);
    d.hasPeer = d.counterSubConfirmed = true;
    d.subscriptionId = 1;
    CheckDetectSettingsFile();
    CHECK(gSent.empty());  // an unchanged file is not read again; the next wakeup sends

    // The initial notify was not answered: the keys go first, then the rest.
    PushSettingsFileToDetect(d);
    CHECK(gSent.size() == 1 && gSent[0].part == 0 && d.settingsAcked == 0 && !d.pendingSettingsPush);
    Answer(gSent[0], 0);
    CHECK(gSent.size() == 2 && gSent[1].part == 3 && d.settingsAcked == 0);
    Answer(gSent[1], 0);
    CHECK(gSent.size() == 2 && d.settingsAcked == 100 && !d.pendingSettingsPush);

    // A change during a push: the late answer to the older push says nothing about the newer.
    gFile = 101;
    CheckDetectSettingsFile();
    gFile = 102;
    CheckDetectSettingsFile();
    CHECK(gSent.size() == 4 && gSent[3].version == 102);
    Answer(gSent[2], 0);
    CHECK(d.settingsAcked == 100);
    Answer(gSent[3], 0);
    CHECK(d.settingsAcked == 102);

    // No answer: sent again at the next wakeup. A refusal is kept and not repeated.
    gFile = 103;
    CheckDetectSettingsFile();
    gSent[4].ec->OnResponseTimeout(gSent[4].ec);
    CHECK(d.pendingSettingsPush && d.settingsAcked == 102);
    PushSettingsFileToDetect(d);
    Answer(gSent[5], 0x21);
    CHECK(d.settingsRefused == 103 && d.settingsAcked == 102 && !d.pendingSettingsPush);

    // A new subscription while a push is open, and a Detect removed meanwhile.
    gFile = 104;
    CheckDetectSettingsFile();
    d.pushEc = NULL;
    Answer(gSent[6], 0);
    CHECK(d.settingsAcked == 102);
    gFile = 105;
    CheckDetectSettingsFile();
    gDetects.clear();
    Answer(gSent[7], 0);
    CHECK(gDetects.empty());
    for (size_t i = 0; i < gSent.size(); ++i)
        CHECK(!gSent[i].ec->open);  // every exchange was closed exactly once
    puts("ok");
    return 0;
}
