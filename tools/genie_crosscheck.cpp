// Standalone Tapsa probe. Only feed complete raw-DEFLATE streams from the
// offline comparison or the synthetic tests. No filenames or write operations.
#include <genie/dat/DatFile.h>

#include <algorithm>
#include <array>
#include <charconv>
#include <iomanip>
#include <iostream>
#include <iterator>
#include <limits>
#include <set>
#include <sstream>
#include <stdexcept>
#include <string_view>

namespace {
constexpr std::array<int, 4> rams{1258, 35, 422, 548};

int slot(std::string_view arg) {
    int value;
    const auto end = arg.data() + arg.size();
    const auto parsed = std::from_chars(arg.data(), end, value);
    if (parsed.ec != std::errc{} || parsed.ptr != end || value < 0)
        throw std::invalid_argument("bad slot");
    return value;
}

const genie::Unit& unit(const genie::Civ& civ, int id) {
    // Tapsa leaves a default-constructed Unit at a null pointer.
    if (!civ.UnitPointers.at(id) || civ.Units.at(id).ID != id)
        throw std::runtime_error("missing or mismatched unit");
    return civ.Units.at(id);
}

void project(std::ostream& out, const genie::DatFile& dat, int civ, int resource) {
    const auto& player = dat.Civs.at(civ);
    out << std::setprecision(std::numeric_limits<float>::max_digits10);
    auto row = [&](const char* name, auto... fields) {
        out << name;
        ((out << ' ' << +fields), ...);  // Print byte fields as numbers.
        out << '\n';
    };
    row("tables", dat.Civs.size(), dat.UnitHeaders.size(), dat.Effects.size(), dat.Techs.size());
    row("civ", civ, player.TechTreeID, player.TeamBonusID);
    for (int id : rams) {
        const auto& u = unit(player, id);
        if (u.Type != genie::UT_Creatable)
            throw std::runtime_error("expected creatable");
        row("ram", id, u.Type, u.Class, u.CopyID, u.BaseID, u.Enabled, u.Disabled,
            u.HitPoints, u.Speed, u.Type50.BaseArmor);
        for (const auto& a : u.Type50.Attacks)
            row("attack", id, a.Class, a.Amount);
        for (const auto& a : u.Type50.Armours)
            row("armour", id, a.Class, a.Amount);
        for (const auto& c : u.Creatable.ResourceCosts)
            row("cost", id, c.Type, c.Amount, c.Flag);
        for (const auto& p : u.Creatable.TrainLocations)
            row("train", id, p.LocationID, p.QueueTime, p.ButtonID, p.HotKeyID);
    }

    const auto& obj = unit(dat.Civs.at(0), resource);
    row("object", resource, obj.Type, obj.Class, obj.HitPoints, obj.DeadUnitID,
        obj.ResourceCapacity, obj.ResourceDecay, obj.ResourceGatherGroup,
        obj.ObstructionType, obj.ObstructionClass, obj.CollisionSize.x, obj.CollisionSize.y);
    for (const auto& s : obj.ResourceStorages)
        row("storage", resource, s.Type, s.Amount, s.Flag);

    // Select by operand, without treating every hit as an upgrade.
    std::set<int> effects;
    auto ram = [](int id) { return std::find(rams.begin(), rams.end(), id) != rams.end(); };
    for (size_t e = 0; e < dat.Effects.size(); ++e) {
        const auto& commands = dat.Effects[e].EffectCommands;
        for (size_t i = 0; i < commands.size(); ++i) {
            const auto& c = commands[i];
            if (ram(c.A) || ram(c.B)) {
                row("command", e, i, c.Type, c.A, c.B, c.C, c.D);
                effects.insert(e);
            }
        }
    }
    for (size_t i = 0; i < dat.Techs.size(); ++i) {
        const auto& tech = dat.Techs[i];
        if (!effects.count(tech.EffectID))
            continue;
        row("tech", i, tech.EffectID, tech.Civ, tech.RequiredTechCount);
        for (int required : tech.RequiredTechs)
            row("requires", i, required);
        for (const auto& c : tech.ResourceCosts)
            row("research_cost", i, c.Type, c.Amount, c.Flag);
        for (const auto& p : tech.ResearchLocations)
            row("research", i, p.LocationID, p.QueueTime, p.ButtonID, p.HotKeyID);
    }
}
}  // namespace

int main(int argc, char** argv) try {
    if (argc != 3)
        return 2;
    const int civ = slot(argv[1]), resource = slot(argv[2]);
    std::istringstream input(std::string{std::istreambuf_iterator<char>(std::cin), {}});
    genie::DatFile dat;
    dat.setGameVersion(genie::GV_C2);
    auto* output = std::cout.rdbuf(std::cerr.rdbuf());  // Keep library diagnostics out of rows.
    dat.readObject(input);
    std::cout.rdbuf(output);
    if (dat.FileVersion != "VER 8.9" || dat.getGameVersion() != genie::GV_C32 ||
        dat.Civs.empty() || dat.UnitHeaders.empty() || dat.Effects.empty() || dat.Techs.empty())
        return 2;

    std::ostringstream rows;
    project(rows, dat, civ, resource);
    std::cout << rows.str() << std::flush;
    return std::cout ? 0 : 2;
} catch (const std::exception&) {
    std::cerr << "Tapsa read or selection failed\n";
    return 2;
}
