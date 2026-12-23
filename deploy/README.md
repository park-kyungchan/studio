# studio 설치·사용·삭제 안내

root 권한 SSH 창에서 실행한다. 에이전트 세션이나 터미널이 아닌 곳에서는
`find`, `rows`, `look`, `header`, `export`, `serve`, `phone`이 거부된다(종료 코드 3;
`/var/lib/studio/rows-may-go-to`에 제공자를 적어 둔 경우에만 허용).

## 설치
저장소 체크아웃에서 실행한다(재실행 시 데이터 유지):
```bash
sudo deploy/install
```
`/var/lib/studio/{inbox,files,export,pg,run}`(0700), 컨테이너 `studio-pg`(네트워크 없음,
소켓 `/var/lib/studio/run`), `/opt/studio`(해시 검증 venv), `/usr/local/bin/studio`를 만든다.

## 폴더 올리기 및 가져오기
PC에서 `/var/lib/studio/inbox`로 직접 `scp`한다(`/root/workspace` 등 작업 디렉터리를 거치지 않는다):
```bash
scp -r "<PC 폴더>" root@<서버>:/var/lib/studio/inbox/
studio intake /var/lib/studio/inbox/<폴더> --purpose "<목적>" --who "<이름>"
```
직원·아동 자료는 두 번에 나누어 올린다. 여유 디스크에서 폴더 크기의 2.5배를 뺀 값이
15 GiB 미만이면 거부된다. ID 확인은 `studio list`.

## 확인·검색
```bash
studio look <import_id>
studio find <import_id> "<검색어>"
studio rows <import_id> "<파일명>" ["<시트명>"]
```

## 휴대폰 보기
```bash
studio phone <import_id>
```
루프백과 tailnet 포트 `8455`(funnel 불가)로만 연다. 출력된 주소를 열고 `Ctrl-C`로 끝낸다.
종료 후 `tailscale serve status --json`에 `8455`가 남으면 경고한다.

## 1건 삭제 / 전체 삭제
```bash
studio destroy <import_id>   # 가져오기 1건과 참조 없는 원본 삭제
studio remove-all            # 삭제 대상과 크기만 표시
studio remove-all --yes      # phone 종료, 컨테이너·폴더·명령 전체 삭제
```

## 강제 종료된 가져오기가 남기는 것 (수동)
`kill -9` 등으로 끊기면 DB 행은 롤백되지만 `files/`에 참조 없는 원본, `.tmp.*`,
`.reader_tmp/nd_*.jsonl`이 남을 수 있다. 다른 가져오기가 없을 때만 실행된다:
```bash
studio orphans
```
나온 파일을 확인한 뒤, 실행 중인 가져오기가 없을 때 직접 지운다.
