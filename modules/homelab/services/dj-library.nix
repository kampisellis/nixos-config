{
  config,
  lib,
  pkgs,
  ...
}:

let
  cfg = config.homelab;
  svcCfg = cfg.djLibrary;
  audioRoot = "/mnt/nas-data/Giannis/Library/Audio";
  managerScript = "${audioRoot}/_tools/dj_manager.py";
  curateScript = "${audioRoot}/_tools/dj_curate.py";

  flacDetective = pkgs.python3Packages.buildPythonPackage {
    pname = "flac-detective";
    version = "1.13.0";
    format = "wheel";
    src = pkgs.fetchurl {
      url = "https://files.pythonhosted.org/packages/3d/fb/f185249800e79a74a8b07d792ca41e513b78e2ee56ff3cf805f026b487d6/flac_detective-1.13.0-py3-none-any.whl";
      sha256 = "6935be5d67711a82157e671e2fb5b9943fcc433e22b4a56ae1636d31d30ca93a";
    };
    dependencies = with pkgs.python3Packages; [
      numpy
      scipy
      mutagen
      soundfile
      rich
    ];
    doCheck = false;
  };

  djPython = pkgs.python3.withPackages (ps: [
    ps.mutagen
    ps.numpy
    ps.scipy
    ps.soundfile
    ps.rich
    ps.openpyxl
    ps.requests
    ps.pillow
    flacDetective
  ]);

  djPackages = [
    djPython
    pkgs.ffmpeg
    pkgs.flac
    pkgs.rsgain
    pkgs.yt-dlp
    pkgs.sqlite
    pkgs.chromaprint
    pkgs.rclone
    pkgs.zfs
    pkgs.util-linux
    pkgs.coreutils
  ];

  djSync = pkgs.writeShellScriptBin "dj-sync" ''
    export PATH="/run/wrappers/bin:${lib.makeBinPath djPackages}:/run/current-system/sw/bin:$PATH"
    if [ ! -f "${managerScript}" ]; then
      echo "dj_manager.py not found at ${managerScript}" >&2
      exit 1
    fi
    exec ${djPython}/bin/python3 "${managerScript}" "$@"
  '';

  djCurate = pkgs.writeShellScriptBin "dj-curate" ''
    export PATH="/run/wrappers/bin:${lib.makeBinPath djPackages}:/run/current-system/sw/bin:$PATH"
    if [ ! -f "${curateScript}" ]; then
      echo "dj_curate.py not found at ${curateScript}" >&2
      exit 1
    fi
    exec ${djPython}/bin/python3 "${curateScript}" "$@"
  '';

  djSyncGuarded = pkgs.writeShellScript "dj-sync-guarded" ''
    set -euo pipefail
    mkdir -p "${audioRoot}/_tools"
    exec 9>"${audioRoot}/_tools/.drain.lock"
    exec 8>"${audioRoot}/_tools/.pipeline.lock"
    if ! ${pkgs.util-linux}/bin/flock -n 9 || ! ${pkgs.util-linux}/bin/flock -n 8; then
      echo "[dj-sync] Deferred: active curation or drain job holds lock." >&2
      exit 0
    fi
    exec ${djSync}/bin/dj-sync sync --limit 120
  '';
in
{
  options.homelab.djLibrary = {
    enable = lib.mkEnableOption "Automated DJ music library sync timer and dj-sync CLI";

    curatePackage = lib.mkOption {
      type = lib.types.package;
      internal = true;
      description = "Internal dj-curate wrapper package with full djPackages PATH.";
    };
  };

  config = lib.mkIf (cfg.enable && svcCfg.enable) {
    homelab.djLibrary.curatePackage = djCurate;

    environment.systemPackages = [
      djSync
      djCurate
    ];

    systemd.services.dj-library-sync = {
      description = "DJ Music Library Sync (_Inbox, wishlist.md, queued tracks)";
      after = [
        "network-online.target"
        "slskd.service"
      ];
      wants = [ "network-online.target" ];
      unitConfig = {
        RequiresMountsFor = "/mnt/nas-data";
        ConditionPathIsMountPoint = "/mnt/nas-data";
        ConditionPathExists = managerScript;
      };
      serviceConfig = {
        Type = "oneshot";
        User = cfg.user;
        Group = "users";
        UMask = "0022";
        # Deliberately omit NoNewPrivileges so sudo -n can read root-only secrets when needed
        ExecStart = "${djSyncGuarded}";
        Nice = 10;
        IOSchedulingClass = "idle";
        Environment = [ "PYTHONUNBUFFERED=1" ];
      };
    };

    systemd.timers.dj-library-sync = {
      description = "Weekly DJ Music Library Sync timer";
      wantedBy = [ "timers.target" ];
      timerConfig = {
        OnCalendar = "Sun *-*-* 05:30:00";
        Persistent = true;
        RandomizedDelaySec = "15m";
      };
    };
  };
}
