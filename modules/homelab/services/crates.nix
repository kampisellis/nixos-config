{
  config,
  lib,
  pkgs,
  ...
}:

let
  cfg = config.homelab;
  svcCfg = cfg.crates;
  audioRoot = "/mnt/nas-data/Giannis/Library/Audio";

  cratesPython = pkgs.python3.withPackages (ps: [
    ps.fastapi
    ps.uvicorn
    ps.jinja2
    ps.python-multipart
    ps.requests
  ]);

  cratesSrc = lib.cleanSourceWith {
    src = ../../../apps/crates;
    filter =
      path: _type:
      let
        base = baseNameOf (toString path);
      in
      base != "__pycache__" && !(lib.hasSuffix ".pyc" base) && base != ".pytest_cache";
  };
in
{
  options.homelab.crates = {
    enable = lib.mkEnableOption "Crates DJ library & curation web control center";
  };

  config = lib.mkIf (cfg.enable && svcCfg.enable) {
    assertions = [
      {
        assertion = cfg.djLibrary.enable;
        message = "homelab.crates requires homelab.djLibrary.enable = true for dj-curate.";
      }
    ];

    homelab.services.crates = {
      name = "Crates";
      subdomain = "crates";
      upstream = "http://127.0.0.1:${toString cfg.ports.crates}";
      group = "Apps & Data";
      icon = "mdi-disc-player-#38bdf8";
      description = "DJ Library & Curation";
      siteMonitor = "http://127.0.0.1:${toString cfg.ports.crates}/health";
      order = 45;
    };

    systemd.services.dj-crates = {
      description = "Crates DJ Library & Curation Control Center";
      after = [
        "network-online.target"
        "slskd.service"
      ];
      wants = [ "network-online.target" ];
      wantedBy = [ "multi-user.target" ];
      unitConfig = {
        RequiresMountsFor = "/mnt/nas-data";
        ConditionPathIsMountPoint = "/mnt/nas-data";
      };
      path = [
        cfg.djLibrary.curatePackage
        pkgs.zfs
        pkgs.systemd
        pkgs.util-linux
        pkgs.coreutils
      ];
      environment = {
        HOME = "/var/cache/dj-crates";
        XDG_CACHE_HOME = "/var/cache/dj-crates";
        XDG_CONFIG_HOME = "/var/cache/dj-crates/config";
        PYTHONUNBUFFERED = "1";
        PYTHONDONTWRITEBYTECODE = "1";
        PYTHONPATH = "${cratesSrc}";
        CRATES_HOST = "127.0.0.1";
        CRATES_PORT = toString cfg.ports.crates;
        CRATES_ORIGIN = "https://crates.${cfg.domain}";
        CRATES_AUDIO_ROOT = audioRoot;
        CRATES_SLSKD_URL = "http://127.0.0.1:${toString cfg.ports.slskd}";
        CRATES_DJ_CURATE_BIN = "${cfg.djLibrary.curatePackage}/bin/dj-curate";
      };
      serviceConfig = {
        Type = "simple";
        User = cfg.user;
        Group = "users";
        UMask = "0022";
        WorkingDirectory = "${cratesSrc}";
        CacheDirectory = "dj-crates";
        StateDirectory = "dj-crates";
        LoadCredential = [
          "slskd_env:${cfg.secretsDir}/slskd.env"
          "lastfm_env:${cfg.secretsDir}/lastfm.env"
        ];
        ExecStart = "${cratesPython}/bin/uvicorn crates.main:app --host 127.0.0.1 --port ${toString cfg.ports.crates} --workers 1 --proxy-headers";
        Restart = "on-failure";
        RestartSec = "5s";
        NoNewPrivileges = true;
        PrivateTmp = true;
        ProtectSystem = "strict";
        ProtectHome = true;
        ProtectKernelTunables = true;
        ProtectKernelModules = true;
        ProtectControlGroups = true;
        CapabilityBoundingSet = "";
        LockPersonality = true;
        RestrictNamespaces = true;
        RestrictAddressFamilies = [
          "AF_INET"
          "AF_INET6"
          "AF_UNIX"
        ];
        ReadWritePaths = [ audioRoot ];
      };
    };
  };
}
