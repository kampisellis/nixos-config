{
  config,
  lib,
  pkgs,
  ...
}:

let
  cfg = config.homelab;
  svcCfg = cfg.slskd;
  stagingDir = "/mnt/nas-data/Giannis/Library/Audio/_Staging/slskd";
in
{
  options.homelab.slskd = {
    enable = lib.mkEnableOption "slskd Soulseek client for on-demand lossless audio staging";
  };

  config = lib.mkIf (cfg.enable && svcCfg.enable) {
    services.slskd = {
      enable = true;
      package = pkgs.slskd;
      inherit (cfg) user;
      group = "users";
      # Reverse-proxied via Caddy (homelab.services.slskd), never nginx
      domain = null;
      # Behind 5G CPE (CGNAT): run in passive mode with no inbound firewall ports opened
      openFirewall = false;
      # Out-of-repo secret file containing SLSKD_SLSK_USERNAME, SLSKD_SLSK_PASSWORD,
      # SLSKD_USERNAME, SLSKD_PASSWORD, SLSKD_API_KEY (and optional SLSKD_JWT_KEY)
      environmentFile = "${cfg.secretsDir}/slskd.env";

      settings = {
        directories = {
          downloads = "${stagingDir}/complete";
          incomplete = "${stagingDir}/incomplete";
        };

        shares = {
          # Read-only share of the unified DJ Music library so Soulseek peers do not auto-ban a 0-share user
          directories = [
            "/mnt/nas-data/Giannis/Library/Audio/Music"
          ];
          filters = [
            "\\.ini$"
            "Thumbs\\.db$"
            "\\.DS_Store$"
            "\\.md$"
            "\\.db$"
            "^\\.incoming_"
            "^\\.down_"
            "\\.tmp$"
          ];
        };

        soulseek = {
          description = "Greek & International FLAC collector. Happy sharing!";
          listen_ip_address = "0.0.0.0";
          listen_port = 50300;
          distributed_network.disable_children = true;
        };

        global = {
          upload = {
            slots = 4;
            speed_limit = 2048;
          };
          download = {
            slots = 8;
          };
        };

        web = {
          ip_address = "127.0.0.1";
          port = cfg.ports.slskd;
          https.disabled = true;
          authentication.disabled = false;
        };

        retention = {
          search = 1440;
          transfers = {
            download = {
              succeeded = 1440;
              errored = 1440;
              cancelled = 1440;
            };
            upload = {
              succeeded = 1440;
              errored = 1440;
              cancelled = 1440;
            };
          };
          files = {
            complete = 10080;
            incomplete = 1440;
          };
        };
      };
    };

    homelab.services.slskd = {
      name = "slskd";
      subdomain = "slskd";
      upstream = "http://127.0.0.1:${toString cfg.ports.slskd}";
      group = "Apps & Data";
      icon = "sh-slskd.svg";
      description = "Soulseek Audio Staging";
      siteMonitor = "http://127.0.0.1:${toString cfg.ports.slskd}/health";
      order = 50;
    };

    # Prevent slskd from starting before /mnt/nas-data is mounted or before secrets are provisioned
    systemd.services.slskd = {
      after = [ "network-online.target" ];
      wants = [ "network-online.target" ];
      unitConfig = {
        RequiresMountsFor = "/mnt/nas-data";
        ConditionPathIsMountPoint = "/mnt/nas-data";
        ConditionFileNotEmpty = "${cfg.secretsDir}/slskd.env";
      };
      serviceConfig = {
        UMask = "0022";
        # .NET 8 named mutex resolves pw_dir via getpwuid() instead of $HOME;
        # mask /home with tmpfs and bind StateDirectory onto /home/${cfg.user} so real home stays hidden.
        ProtectHome = lib.mkForce "tmpfs";
        BindPaths = [ "/var/lib/slskd:/home/${cfg.user}" ];
        RestrictAddressFamilies = [
          "AF_INET"
          "AF_INET6"
          "AF_UNIX"
        ];
      };
    };
  };
}
