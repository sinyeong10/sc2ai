// 증명에 쓰는 상수를 OpenBW 엔진에서 직접 읽는다. 인자: MPQ 폴더, 맵 파일, 넥서스 x, y. 결과는 JSON 한 줄.
// 건설 시간은 건물을 실제로 하나 세워 완성될 때까지 프레임을 세어 구한다(소환 연출이 데이터의 건설 시간 뒤에 붙는다).
#include <cstdint>
#include <cstdio>
#include "bwgame.h"
using namespace bwgame;

int main(int argc, char** argv) {
    if (argc < 5) return 2;
    game_player player;
    player.init(a_string(argv[1]));
    state& st = player.st();
    game_load_functions loader(st);
    loader.load_map_file(a_string(argv[2]), [&] {
        for (int i = 0; i < 2; ++i) {
            st.players[i].controller = player_t::controller_occupied;
            st.players[i].race = race_t::protoss;
        }
    }, false);
    state_functions& f = player.funcs();
    const xy nexus(std::atoi(argv[3]), std::atoi(argv[4]));
    const unit_type_t* probe = f.get_unit_type(UnitTypes::Protoss_Probe);
    const flingy_type_t* move = probe->flingy;
    double norm = 0;  // 방향표가 낼 수 있는 가장 긴 단위 벡터
    for (auto& d : direction_table) norm = std::max(norm, std::hypot(d.x.raw_value / 256.0, d.y.raw_value / 256.0));
    printf("{\"top_speed\":%d,\"acceleration\":%d,\"direction_norm\":%.6f", move->top_speed.raw_value, move->acceleration.raw_value, norm);

    // 일꾼의 중심이 건물에 닿아 설 수 있는 테두리 (pathfinder_find_next_short_path 의 target_unit_bb)
    auto border = [&](xy pos, const unit_type_t* t) {
        printf("[%d,%d,%d,%d]", pos.x - t->dimensions.from.x - probe->dimensions.to.x - 1, pos.y - t->dimensions.from.y - probe->dimensions.to.y - 1,
               pos.x + t->dimensions.to.x + probe->dimensions.from.x + 1, pos.y + t->dimensions.to.y + probe->dimensions.from.y + 1);
    };
    printf(",\"nexus\":");
    border(nexus, f.get_unit_type(UnitTypes::Protoss_Nexus));
    printf(",\"patches\":[");
    bool first = true;
    xy geyser;
    for (unit_t* u : ptr(st.visible_units)) {
        const xy p = u->sprite->position;
        if (u->unit_type->id == UnitTypes::Resource_Vespene_Geyser && f.xy_length(p - nexus) < 400) geyser = p;
        if (!f.unit_is_mineral_field(u) || f.xy_length(p - nexus) >= 384) continue;
        printf("%s{\"x\":%d,\"y\":%d,\"border\":", first ? "" : ",", p.x, p.y);
        border(p, u->unit_type);
        printf("}");
        first = false;
    }
    printf("],\"refinery\":");
    border(geyser, f.get_unit_type(UnitTypes::Protoss_Assimilator));

    printf(",\"train\":{");
    first = true;
    for (UnitTypes id : {UnitTypes::Protoss_Probe, UnitTypes::Protoss_Zealot, UnitTypes::Protoss_Dragoon}) {
        printf("%s\"%d\":%d", first ? "" : ",", (int)id, f.get_unit_type(id)->build_time + 1);  // secondary_order_Train: 0 이 된 다음 프레임에 완성
        first = false;
    }
    printf("},\"build\":{");
    first = true;
    xy at = nexus + xy(0, -192);
    for (UnitTypes id : {UnitTypes::Protoss_Pylon, UnitTypes::Protoss_Gateway, UnitTypes::Protoss_Assimilator, UnitTypes::Protoss_Cybernetics_Core}) {
        unit_t* b = f.create_unit(f.get_unit_type(id), id == UnitTypes::Protoss_Assimilator ? geyser : at, 0);
        f.replace_sprite_images(b->sprite, f.get_image_type(ImageTypes::IMAGEID_Warp_Anchor), 0_dir);  // order_PlaceProtossBuilding 과 같은 순서
        f.set_unit_order(b, f.get_order_type(Orders::IncompleteWarping));
        int n = 0;
        while (!f.u_completed(b) && n < 5000) { f.next_frame(); ++n; }
        printf("%s\"%d\":%d", first ? "" : ",", (int)id, n);
        first = false;
        f.kill_unit(b);
        f.next_frame();
    }
    printf("}}\n");
}
