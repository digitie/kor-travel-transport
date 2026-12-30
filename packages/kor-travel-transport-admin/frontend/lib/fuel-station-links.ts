export type FuelStationDestination = {
 name: string;
 address?: string | null;
 latitude?: number | null;
 longitude?: number | null;
};
export type FuelStationLinkTarget = FuelStationDestination & { station_key: string };
export type MapLink = {label:string;url:string;fallback?:string};
const located=(s:FuelStationDestination)=>typeof s.latitude==="number"&&Number.isFinite(s.latitude)&&Math.abs(s.latitude)<=90&&typeof s.longitude==="number"&&Number.isFinite(s.longitude)&&Math.abs(s.longitude)<=180;
// MCP 위젯도 이 파일을 묶어 쓰므로 패키지를 가져오지 않는다. 규칙은 `@kor-travel/ui/map-directions`와 같다.
/** 카카오맵은 쉼표로 이름과 좌표를 나눈다. */
const kakaoName=(name:string)=>encodeURIComponent(name.replaceAll(","," "));
const search=(s:FuelStationDestination)=>[s.name,s.address].filter(Boolean).join(" ");
/** 유가 지도가 받는 범위. 일반 지도 앱의 길찾기에는 적용하지 않는다. */
export function isFuelMapPoint(longitude: number | null | undefined, latitude: number | null | undefined) {
  return typeof longitude === "number" && Number.isFinite(longitude) && longitude >= 124 && longitude <= 132
    && typeof latitude === "number" && Number.isFinite(latitude) && latitude >= 32 && latitude <= 39.5;
}

/** 출발 위치·검색 반경·가격·인증 정보는 공유 주소에 넣지 않는다. */
export function stationShareUrl(station: FuelStationLinkTarget, product: string) {
  if (
    !isFuelMapPoint(station.longitude, station.latitude) ||
    !/^[1-9][0-9]*$/.test(station.station_key) ||
    !Number.isSafeInteger(Number(station.station_key)) ||
    !["B027", "D047", "B034", "K015"].includes(product)
  ) return null;
  const query = new URLSearchParams({
    latitude: String(station.latitude),
    longitude: String(station.longitude),
    product,
    station: station.station_key,
  });
  return `https://fuel.digitie.mywire.org/?${query}`;
}

export function stationMapLinks(station:FuelStationDestination):MapLink[]{
 const name=kakaoName(station.name),query=encodeURIComponent(search(station));
 const naver=`https://map.naver.com/p/search/${query}`;
 const google=`https://www.google.com/maps/search/?api=1&query=${query}`;
 if(!located(station))return [{label:"네이버지도 검색",url:naver},{label:"Google 지도 검색",url:google}];
 const lat=station.latitude!,lon=station.longitude!;
 return [
  {label:"네이버지도",url:`nmap://route/car?${new URLSearchParams({dlat:String(lat),dlng:String(lon),dname:station.name,appname:"https://fuel.digitie.mywire.org"})}`,fallback:naver},
  {label:"카카오맵",url:`https://map.kakao.com/link/to/${name},${lat},${lon}`},
  {label:"Google 지도",url:`https://www.google.com/maps/dir/?${new URLSearchParams({api:"1",destination:`${lat},${lon}`,travelmode:"driving"})}`},
  {label:"Apple 지도",url:`https://maps.apple.com/directions?${new URLSearchParams({destination:`${lat},${lon}`,mode:"driving"})}`},
 ];
}
export function stationAppShare(station:FuelStationDestination){
 const url=located(station)?`https://map.kakao.com/link/map/${kakaoName(station.name)},${station.latitude},${station.longitude}`:stationMapLinks(station)[0]?.url;
 return {title:station.name,text:search(station),url};
}
