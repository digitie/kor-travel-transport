import {describe,it,expect} from "vitest";
import {stationMapLinks,stationShareUrl,stationAppShare} from "../../kor-travel-transport-admin/frontend/lib/fuel-station-links";
const station={station_key:"1",name:"A & <주유소>",address:"서울시 / 가로 1",latitude:37.5,longitude:127,price:1500};
describe("주유소 공유와 지도 앱 연결",()=>{
 it("주유소 좌표/유종만 공유하고 출발 위치·가격·토큰을 넣지 않는다",()=>{const url=new URL(stationShareUrl(station,"D047")!);expect(url.origin).toBe("https://fuel.digitie.mywire.org");expect([...url.searchParams.keys()].sort()).toEqual(["latitude","longitude","product","station"]);expect(url.searchParams.get("latitude")).toBe("37.5");expect(url.searchParams.get("station")).toBe("1");});
 it("지도별 좌표 순서와 인코딩을 보존한다",()=>{const links=stationMapLinks(station);expect(links).toHaveLength(4);const n=new URL(links[0].url);expect(n.protocol).toBe("nmap:");expect(n.searchParams.get("dlat")).toBe("37.5");expect(n.searchParams.get("dlng")).toBe("127");expect(n.searchParams.get("dname")).toBe(station.name);expect(links[0].fallback).toMatch(/^https:\/\/map.naver.com\/p\/search\//);expect(links[1].url).toContain(",37.5,127");expect(new URL(links[3].url).searchParams.get("destination")).toBe("37.5,127");});
 it("마이현대 등 앱 공유는 목적지 지도 링크를 제공한다",()=>{const share=stationAppShare(station);expect(share.url).toMatch(/^https:\/\/map.kakao.com\/link\/map\//);expect(share.title).toBe(station.name);expect(share).not.toHaveProperty("target");});
 it("좌표가 없으면 허위 위치 링크를 만들지 않고 검색만 제공한다",()=>{const s={...station,latitude:null};expect(stationShareUrl(s,"B027")).toBeNull();expect(stationMapLinks(s)).toHaveLength(2);expect(stationMapLinks(s).every(x=>x.label.endsWith("검색"))).toBe(true);});
});

// Pinvi의 fuelStationUrl.test.ts와 웹의 fuel-station-share.test.ts가 같은 예시를 검사한다.
describe("Fuel 웹 공유 주소 호환성", () => {
  const target = {
    ...station, station_key: "128", latitude: 36.765, longitude: 127.123,
    origin: "37,128", token: "private",
  };

  it.each(["B027", "D047", "B034", "K015"])("%s의 주유소 위치·공개 키·유종만 보낸다", product => {
    const url = new URL(stationShareUrl(target, product)!);
    expect(url.pathname + url.search).toBe(
      `/?latitude=36.765&longitude=127.123&product=${product}&station=128`,
    );
    expect(url.hash).toBe("");
  });

  it.each(["0", "0128", "A0012468", "9007199254740992"])("공개 키 %s를 거절한다", station_key => {
    expect(stationShareUrl({ ...target, station_key }, "B027")).toBeNull();
  });

  it("지원하지 않는 유종과 유효하지 않은 좌표를 거절한다", () => {
    expect(stationShareUrl(target, "C004")).toBeNull();
    expect(stationShareUrl({ ...target, longitude: 181 }, "B027")).toBeNull();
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
  ])("수신 범위 밖이거나 유한하지 않은 좌표 %s, %s는 공유하지 않는다", (latitude, longitude) => {
    expect(stationShareUrl({ ...target, latitude, longitude }, "B027")).toBeNull();
  });

  it.each([[32, 124], [39.5, 132]])("경계 좌표 %s, %s도 정확하게 공유한다", (latitude, longitude) => {
    const url = new URL(stationShareUrl({ ...target, latitude, longitude }, "B027")!);
    expect(url.search).toBe(`?latitude=${latitude}&longitude=${longitude}&product=B027&station=128`);
  });

  it("Fuel 범위 밖에서도 일반 지도 앱의 길찾기는 유지한다", () => {
    const destination = { ...target, latitude: 40 };
    expect(stationShareUrl(destination, "B027")).toBeNull();
    expect(stationMapLinks(destination)[0].url).toMatch(/^nmap:/);
  });
});
