import {describe,it,expect} from "vitest";
import {parseSharedStation,sharedStationPath,readSharedStation} from "./fuel-station-share";
import { stationShareUrl } from "./fuel-station-links";
const query=new URLSearchParams("station=42&latitude=37.5&longitude=127&product=D047");
const item={id:42,kind:"fuel_station",source:"opinet_browser",name:"공유 주유소",latitude:37.5,longitude:127,updated_at:"2026-11-28T00:00:00Z",prices:[{product_code:"B027",price:1700,observed_at:"2026-11-28T00:00:00Z"}]};
describe("공유 주유소 읽기 경계",()=>{
 it("정상 ID와 목적지 좌표만 받고 기존 공개 reader 경로로 좁게 조회한다",()=>{const q=parseSharedStation(query)!;expect(q).toMatchObject({station:"42",latitude:37.5,product:"D047"});const [path,search]=sharedStationPath(q).split("?");expect(path).toBe("fuel/places");const p=new URLSearchParams(search);expect(p.get("source")).toBe("opinet_browser");expect(p.get("cluster")).toBe("false");expect(Number(p.get("max_lat"))-Number(p.get("min_lat"))).toBeCloseTo(.002);expect(p.get("limit")).toBe("100");expect(readSharedStation({items:[item]},q).station?.id).toBe(42);});
 it.each(["station=0","station=1e3","station=9007199254740993","latitude=0","latitude=NaN","longitude=181"])("잘못된 목적지 %s를 조회 전에 거부한다",value=>{const q=new URLSearchParams(query);const [key,v]=value.split("=");q.set(key,v);expect(parseSharedStation(q)).toBeNull();});
 it("등유나 잘못된 유종은 기본 휘발유로 연다",()=>{const q=new URLSearchParams(query);q.set("product","C004");expect(parseSharedStation(q)?.product).toBe("B027");});
 it("ID·위치 불일치와 중복 지점을 해당 지점으로 표시하지 않는다",()=>{const q=parseSharedStation(query)!;expect(readSharedStation({items:[{...item,id:43}]},q).station).toBeNull();expect(readSharedStation({items:[{...item,latitude:37.6}]},q).station).toBeNull();expect(readSharedStation({items:[item,item]},q).station).toBeNull();});
 it("변형된 가격 응답·중복 유종을 거부한다",()=>{const q=parseSharedStation(query)!;expect(()=>readSharedStation({items:[{...item,prices:[{...item.prices[0],price:"1700"}]}]},q)).toThrow();expect(()=>readSharedStation({items:[{...item,prices:[...item.prices,...item.prices]}]},q)).toThrow();});
});

it("마지막 수집이 실패했어도 마지막 성공 뒤 24시간 안이면 지연을 알리지 않는다",()=>{const q=parseSharedStation(query)!;const at=(generated_at:string)=>readSharedStation({items:[item],fuel_prices_stale:true,fuel_prices_last_refreshed_at:"2026-12-23T00:00:00Z",generated_at},q).stale;expect(at("2026-12-23T09:00:00Z")).toBe(false);expect(at("2026-12-24T00:01:00Z")).toBe(true);});
it("공개 읽기 모델 지연과 상태 미제공을 구분한다",()=>{const q=parseSharedStation(query)!;expect(readSharedStation({items:[item],fuel_prices_stale:true},q).stale).toBe(true);expect(readSharedStation({items:[item],fuel_prices_stale:false},q).stale).toBe(false);expect(readSharedStation({items:[item]},q).stale).toBeNull();expect(()=>readSharedStation({items:[item],fuel_prices_stale:"true"},q)).toThrow();});

describe("Pinvi와 위젯에서 보낸 공유 주소", () => {
  const target = { station_key: "128", name: "공유 주유소", latitude: 36.765, longitude: 127.123 };

  it.each(["B027", "D047", "B034", "K015"])("%s의 공개 키와 좌표를 그대로 읽는다", product => {
    const url = new URL(stationShareUrl(target, product)!);
    expect(url.search).toBe(`?latitude=36.765&longitude=127.123&product=${product}&station=128`);
    expect(parseSharedStation(url.searchParams)).toEqual({
      station: "128", latitude: 36.765, longitude: 127.123, product,
    });
  });

  it.each([[32, 124], [39.5, 132]])("경계 좌표 %s, %s와 최대 안전 정수를 허용한다", (latitude, longitude) => {
    const station_key = String(Number.MAX_SAFE_INTEGER);
    const url = new URL(stationShareUrl({ ...target, station_key, latitude, longitude }, "B027")!);
    expect(parseSharedStation(url.searchParams)).toEqual({ station: station_key, latitude, longitude, product: "B027" });
  });

  it.each([
    [31.999, 127.123],
    [39.501, 127.123],
    [36.765, 123.999],
    [36.765, 132.001],
    [NaN, 127.123],
    [36.765, NaN],
    [Infinity, 127.123],
    [36.765, -Infinity],
  ])("좌표 %s, %s를 공유와 직접 입력 양쪽에서 거절한다", (latitude, longitude) => {
    expect(stationShareUrl({ ...target, latitude, longitude }, "B027")).toBeNull();
    const params = new URLSearchParams(query);
    params.set("latitude", String(latitude));
    params.set("longitude", String(longitude));
    expect(parseSharedStation(params)).toBeNull();
  });

  it.each(["0128", "9007199254740992"])("직접 입력한 공개 키 %s도 거절한다", station => {
    const params = new URLSearchParams(query);
    params.set("station", station);
    expect(parseSharedStation(params)).toBeNull();
  });
});
