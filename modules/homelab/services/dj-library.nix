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

  djPython = pkgs.python3.withPackages (ps: [
    ps.mutagen
    ps.numpy
    ps.openpyxl
    ps.requests
    ps.pillow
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
in
{
  options.homelab.djLibrary = {
    enable = lib.mkEnableOption "Automated DJ music library sync timer and dj-sync CLI";
  };

  config = lib.mkIf (cfg.enable && svcCfg.enable) {
    environment.systemPackages = [ djSync ];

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
        ExecStart = "${djSync}/bin/dj-sync sync --limit 120";
        Nice = 10;
        IOSchedulingClass = "idle";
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
