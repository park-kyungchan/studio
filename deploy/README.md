# studio 설치·사용·삭제 안내

root 권한 SSH 창에서 실행한다.

## 설치
저장소 체크아웃에서 실행한다(재실행 시 데이터 유지):
```bash
sudo deploy/install
```
`/var/lib/studio/{inbox,files,export,pg,run}`(0700), 컨테이너 `studio-pg`(네트워크 없음,
소켓 `/var/lib/studio/run`), `/opt/studio`(해시 검증 venv), `/usr/local/bin/studio`를 만든다.
이미 있는 `studio-pg`의 이미지·마운트가 다르거나 네트워크가 `none`이 아니면 설치를 거부한다.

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
# 내용(표·글)과 파일 이름을 함께 찾는다. 이름만 맞는 파일(사진·.hwp 등)은 "files"에 따로 나온다.
studio rows <import_id> "<파일명>" ["<시트명>"]
```

## 휴대폰 보기
```bash
studio phone <import_id>
```
루프백과 tailnet 포트 `8455`(funnel 불가)로만 연다. 출력된 주소를 열고 `Ctrl-C`로 끝낸다.
종료 후 `tailscale serve status --json`에 `8455`가 남으면 경고한다.
한 번에 하나만 실행된다. 명령이 강제 종료되어도 두 자식 프로세스는 함께 끝난다.
`studio serve`의 `--host`는 루프백 주소만 받는다.

## 1건 삭제 / 전체 삭제
```bash
studio destroy <import_id>   # 가져오기 1건과 참조 없는 원본 삭제
studio remove-all            # 삭제 대상과 크기만 표시
studio remove-all --yes      # 컨테이너·폴더·명령 전체 삭제
```
휴대폰 보기가 실행 중이면 `remove-all --yes`는 거부하므로 그 창에서 `Ctrl-C`로 먼저 끝낸다.
Docker로 컨테이너가 없어진 것을 확인하지 못하면 파일을 지우지 않는다. 마지막에 포트 `8455`도 확인한다.

## 지워지지 않고 남는 것
- `destroy`는 `/var/lib/studio/inbox`에 올린 복사본과 `export`로 내보낸 파일을 지우지 않는다.
  확인한 뒤 직접 지운다(다른 곳으로 내보냈다면 그 경로):
  ```bash
  rm -rf /var/lib/studio/inbox/<폴더>
  rm -rf /var/lib/studio/export/<폴더>
  ```
- 명령에 입력한 검색어와 파일명은 셸 히스토리에 남는다.
- 모델(에이전트 세션)이 읽은 내용은 이 서버에 있는 그 세션의 기록에도 남는다.
- Docker 이미지 `postgres:17`은 다른 서비스가 쓸 수 있어 `remove-all` 뒤에도 남는다.

## 강제 종료된 가져오기가 남기는 것 (수동)
`kill -9` 등으로 끊기면 DB 행은 롤백되지만 `files/`에 참조 없는 원본, `.tmp.*`,
`.reader_tmp/nd_*.jsonl`이 남을 수 있다. 다른 가져오기가 없을 때만 실행된다:
```bash
studio orphans
```
나온 파일을 확인한 뒤, 실행 중인 가져오기가 없을 때 직접 지운다.

## 오늘 명단 공개 (GitHub Pages)
`web/list`를 별도 주소에 올리는 일은 사람이 직접 시작한다(병합만으로는 올라가지 않는다):
```bash
gh workflow run list-publish.yml --ref main -f commit=<40자>
```
`main`에 들어간 커밋만 허용되며 정해진 열 파일 외에는 거부된다.
되돌릴 때는 같은 명령에 이전 커밋을 넣는다. 파일 목록이나 보안 정책(CSP)이 지금과 다른 커밋은 거부되므로, 그때는 고친 새 커밋을 올린다.

처음 공개하기 **전에** GitHub에서 정해 둘 것. 하나라도 없으면 이 작업만으로는 안전하지 않다:
1. `main` 보호: PR과 `rust`·`lead-review` 검사 필수, 강제 푸시와 삭제 금지.
2. 환경 `github-pages`: `main`에서만 배포, 승인자는 소유자. 소유자 계정의 토큰을 가진 프로그램도 시작과 승인을 할 수 있으므로, 사람이 눌렀다는 증거는 아니다.
3. 소유자 계정에서 도메인 확인(verified domain).
4. Pages의 Source는 "GitHub Actions". "Deploy from a branch"로 두면 푸시만으로 주소의 내용이 바뀐다.

주소를 내릴 때는 Pages를 끄기 **전에** DNS 줄을 먼저 지운다(다른 저장소가 이름을 가져갈 수 있다).
