{
  config,
  lib,
  pkgs,
  radio-stack,
  ...
}:

let
  cfg = config.homelab;
  svcCfg = cfg.radio;
  system = pkgs.stdenv.hostPlatform.system;

  radioApi = radio-stack.packages.${system}.radio-api;
  radioFrontend = radio-stack.packages.${system}.radio-frontend;

  allowedHosts = [
    svcCfg.publicDomain
    "radio.${cfg.domain}"
  ];

  stationSubmodule = lib.types.submodule (
    { config, ... }:
    {
      options = {
        slug = lib.mkOption {
          type = lib.types.str;
          description = "Short station identifier used for NAS directory and mount slug.";
        };

        name = lib.mkOption {
          type = lib.types.str;
          description = "Display name of the station.";
        };

        description = lib.mkOption {
          type = lib.types.str;
          description = "Short genre/theme description for the station.";
        };

        mount = lib.mkOption {
          type = lib.types.str;
          default = "/listen/${config.slug}";
          description = "Icecast2 mountpoint path.";
        };

        badge = lib.mkOption {
          type = lib.types.nullOr lib.types.str;
          default = null;
          description = "Optional short badge text (e.g. \"NEW\") shown beside the station name.";
        };

        theme = {
          accent = lib.mkOption {
            type = lib.types.str;
            description = "Primary accent hex color.";
          };
          bg = lib.mkOption {
            type = lib.types.str;
            description = "Background hex color.";
          };
          menuBg = lib.mkOption {
            type = lib.types.str;
            description = "Dropdown item background hex color.";
          };
          menuText = lib.mkOption {
            type = lib.types.str;
            description = "Dropdown item text hex color.";
          };
        };
      };
    }
  );

  defaultStations = [
    {
      slug = "riot";
      name = "RIOT";
      description = "Punk / Rock";
      mount = "/listen/riot";
      theme = {
        accent = "#ff2a2a";
        bg = "#000000";
        menuBg = "#1a0000";
        menuText = "#ff2a2a";
      };
    }
    {
      slug = "fuzz";
      name = "FUZZ";
      description = "Stoner / Psych / Blues";
      mount = "/listen/fuzz";
      theme = {
        accent = "#ff9e2c";
        bg = "#0a0500";
        menuBg = "#261400";
        menuText = "#ff9e2c";
      };
    }
    {
      slug = "pulse";
      name = "PULSE";
      description = "Psytrance / Melodic Techno";
      mount = "/listen/pulse";
      theme = {
        accent = "#8cff00";
        bg = "#000800";
        menuBg = "#8cff00";
        menuText = "#000000";
      };
    }
    {
      slug = "nocturne";
      name = "NOCTURNE";
      description = "Lo-fi / Chill / Psybient";
      mount = "/listen/nocturne";
      theme = {
        accent = "#ff66b2";
        bg = "#050014";
        menuBg = "#120030";
        menuText = "#ff66b2";
      };
    }
    {
      slug = "groove";
      name = "GROOVE";
      description = "Reggae / Dub / Ska";
      mount = "/listen/groove";
      theme = {
        accent = "#f0d000";
        bg = "#000a06";
        menuBg = "#002414";
        menuText = "#f0d000";
      };
    }
    {
      slug = "asphalt";
      name = "ASPHALT";
      description = "Hip-Hop / Rap";
      mount = "/listen/asphalt";
      theme = {
        accent = "#c76dff";
        bg = "#080012";
        menuBg = "#6a00b8";
        menuText = "#ffffff";
      };
    }
    {
      slug = "chilly";
      name = "CHILLY";
      description = "Soft Pop";
      mount = "/listen/chilly";
      badge = "NEW";
      theme = {
        accent = "#24b8b8";
        bg = "#000a0c";
        menuBg = "#003b44";
        menuText = "#6ff2ea";
      };
    }
  ];

  # 1. Generated stations.json for radio-api
  stationsJson = pkgs.writeText "radio-stations.json" (
    builtins.toJSON {
      site_name = svcCfg.siteName;
      allowed_hosts = allowedHosts;
      stations = map (
        st:
        {
          inherit (st)
            slug
            name
            description
            mount
            theme
            ;
        }
        // lib.optionalAttrs (st.badge != null && st.badge != "") {
          inherit (st) badge;
        }
      ) svcCfg.stations;
    }
  );

  # 2. Generated Icecast2 XML template (zero secrets in /nix/store; rendered in ExecStartPre)
  renderIcecastMount = st: ''
    <mount type="normal">
        <mount-name>${st.mount}</mount-name>
        <max-listeners>12</max-listeners>
        <charset>UTF-8</charset>
        <public>false</public>
    </mount>
  '';

  icecastTemplate = pkgs.writeText "icecast.xml.template" ''
    <?xml version="1.0"?>
    <icecast>
        <location>Homelab</location>
        <admin>${cfg.email}</admin>
        <hostname>127.0.0.1</hostname>

        <limits>
            <clients>40</clients>
            <sources>${toString (lib.max 16 (builtins.length svcCfg.stations + 4))}</sources>
            <queue-size>262144</queue-size>
            <client-timeout>12</client-timeout>
            <header-timeout>10</header-timeout>
            <source-timeout>10</source-timeout>
            <burst-size>65535</burst-size>
        </limits>

        <authentication>
            <source-password>@ICECAST_SOURCE_PASSWORD@</source-password>
            <relay-password>@ICECAST_RELAY_PASSWORD@</relay-password>
            <admin-user>admin</admin-user>
            <admin-password>@ICECAST_ADMIN_PASSWORD@</admin-password>
        </authentication>

        <listen-socket>
            <port>${toString cfg.ports.icecast}</port>
            <bind-address>127.0.0.1</bind-address>
        </listen-socket>

    ${lib.concatMapStrings renderIcecastMount svcCfg.stations}
        <paths>
            <basedir>${pkgs.icecast}/share/icecast</basedir>
            <logdir>/var/log/icecast</logdir>
            <webroot>${pkgs.icecast}/share/icecast/web</webroot>
            <adminroot>${pkgs.icecast}/share/icecast/admin</adminroot>
            <reportxmldb>${pkgs.icecast}/share/icecast/report-db.xml</reportxmldb>
        </paths>

        <logging>
            <accesslog>access.log</accesslog>
            <errorlog>error.log</errorlog>
            <loglevel>warning</loglevel>
            <logsize>10000</logsize>
        </logging>

        <security>
            <chroot>false</chroot>
            <prng-seed type="profile">linux</prng-seed>
        </security>
    </icecast>
  '';

  icecastRenderScript = pkgs.writeShellScript "icecast-render-config" ''
    set -euo pipefail

    for var in ICECAST_SOURCE_PASSWORD ICECAST_RELAY_PASSWORD ICECAST_ADMIN_PASSWORD; do
      val="''${!var:-}"
      if [[ -z "$val" ]]; then
        echo "ERROR: $var is empty in radio-icecast.env" >&2
        exit 1
      fi
      if [[ ! "$val" =~ ^[A-Za-z0-9._-]+$ ]]; then
        echo "ERROR: $var contains non-XML-safe characters (use openssl rand -hex 24)" >&2
        exit 1
      fi
    done

    umask 0077
    tmp="/run/icecast/icecast.xml.tmp"
    ${pkgs.gawk}/bin/awk '
      {
        gsub("@ICECAST_SOURCE_PASSWORD@", ENVIRON["ICECAST_SOURCE_PASSWORD"])
        gsub("@ICECAST_RELAY_PASSWORD@", ENVIRON["ICECAST_RELAY_PASSWORD"])
        gsub("@ICECAST_ADMIN_PASSWORD@", ENVIRON["ICECAST_ADMIN_PASSWORD"])
        print
      }
    ' "${icecastTemplate}" > "$tmp"
    chmod 0600 "$tmp"
    mv -f "$tmp" /run/icecast/icecast.xml
  '';

  # 3. Generated Liquidsoap 2.x script (validated at build time with `liquidsoap --check --strict`)
  renderStationCall = st: ''
    mk_station(
      slug=${builtins.toJSON st.slug},
      name=${builtins.toJSON "${svcCfg.siteName} - ${st.name}"},
      description=${builtins.toJSON st.description},
      mount=${builtins.toJSON st.mount}
    )
  '';

  liquidsoapSource = ''
    settings.init.daemon.set(false)
    settings.log.stdout.set(true)
    settings.log.file.set(false)
    settings.server.telnet.set(false)

    icecast_password = environment.get("ICECAST_SOURCE_PASSWORD")
    internal_token = environment.get("INTERNAL_API_TOKEN")
    api_base = "http://127.0.0.1:${toString cfg.ports.radioApi}"

    if icecast_password == "" or internal_token == "" then
      log.critical(label="radio", "Missing ICECAST_SOURCE_PASSWORD or INTERNAL_API_TOKEN")
      shutdown()
    end

    def next_track(slug) =
      try
        resp = http.get(
          timeout=3.0,
          headers=[("X-Internal-Token", internal_token)],
          "#{api_base}/api/internal/next/#{slug}"
        )
        if resp.status_code == 200 then
          uri = string.trim("#{resp}")
          if uri != "" then
            request.create(uri)
          else
            null
          end
        elsif resp.status_code == 204 then
          null
        else
          log.important(label="radio-#{slug}", "next track HTTP #{resp.status_code}")
          null
        end
      catch err do
        log.important(label="radio-#{slug}", "next track request failed: #{err}")
        null
      end
    end

    def station_default_cross(slug) =
      if slug == "pulse" then
        9.5
      elsif slug == "nocturne" then
        9.0
      elsif slug == "chilly" then
        8.5
      elsif slug == "groove" then
        8.0
      elsif slug == "fuzz" then
        7.5
      elsif slug == "asphalt" then
        7.0
      elsif slug == "riot" then
        6.0
      else
        7.5
      end
    end

    def clamp_float(v, lo, hi) =
      if v < lo then
        lo
      elsif v > hi then
        hi
      else
        v
      end
    end

    def dj_transition(default_cross, a, b) =
      raw_fo = float_of_string(default=default_cross * 0.90, a.metadata["liq_fade_out"])
      raw_fi = float_of_string(default=default_cross * 0.40, b.metadata["liq_fade_in"])
      fo = clamp_float(raw_fo, 0.4, 12.0)
      fi = clamp_float(raw_fi, 0.4, 6.0)

      # IEEE-754 note: `not (a.db_level >= -36.0)` cleanly catches BOTH quiet tails AND -nan silence.
      if not (a.db_level >= -36.0) then
        # Outgoing tail is already quiet/silent: bring incoming track in swiftly so there is zero dead gap.
        add(normalize=false, [
          fade.in(type="sin", duration=clamp_float(fi * 0.45, 0.4, 2.0), initial_metadata=b.metadata, b.source),
          fade.out(type="sin", duration=clamp_float(fo * 0.70, 0.4, 8.0), initial_metadata=a.metadata, a.source)
        ])
      elsif not (b.db_level >= -34.0) and a.db_level > -20.0 then
        # Incoming track has a soft ambient intro: preserve its intro clarity over the long outgoing fade.
        add(normalize=false, [
          fade.in(type="sin", duration=clamp_float(fi * 0.50, 0.4, 2.5), initial_metadata=b.metadata, b.source),
          fade.out(type="sin", duration=fo, initial_metadata=a.metadata, a.source)
        ])
      else
        # Standard asymmetric equal-power DJ blend: audible incoming bloom underneath long silky fade-out.
        add(normalize=false, [
          fade.in(type="sin", duration=fi, initial_metadata=b.metadata, b.source),
          fade.out(type="sin", duration=fo, initial_metadata=a.metadata, a.source)
        ])
      end
    end

    def report_track(slug, is_first, default_cross, m) =
      track_id_str = m["radio_track_id"]
      rel_path = m["radio_rel_path"]
      filename = m["filename"]
      artist = m["artist"]
      title = m["title"]
      album = m["album"]

      # Filter out empty metadata emitted by silent fallback (mksafe)
      if track_id_str != "" or filename != "" or rel_path != "" or artist != "" or title != "" then
        track_id = int_of_string(default=0, track_id_str)
        track_duration = float_of_string(default=0.0, m["duration"])
        eff_duration = float_of_string(default=0.0, m["radio_eff_duration"])
        cross_dur = float_of_string(default=default_cross, m["liq_cross_duration"])
        report_delay =
          if is_first then
            0.0
          else
            clamp_float(cross_dur * 0.40, 0.5, 3.5)
          end
        payload = json.stringify(compact=true, {
          station = slug,
          track_id = track_id,
          filename = filename,
          rel_path = rel_path,
          artist = artist,
          title = title,
          album = album,
          duration = track_duration,
          eff_duration = eff_duration
        })
        thread.run(delay=report_delay, fast=false, {
          try
            resp = http.post(
              timeout=2.0,
              headers=[
                ("Content-Type", "application/json"),
                ("X-Internal-Token", internal_token)
              ],
              data=payload,
              "#{api_base}/api/internal/track"
            )
            if resp.status_code >= 400 then
              log.important(label="radio-#{slug}", "track report HTTP #{resp.status_code}")
            end
          catch err do
            log.important(label="radio-#{slug}", "track report failed: #{err}")
          end
        })
      end
    end

    def mk_station(~slug, ~name, ~description, ~mount) =
      default_cross = station_default_cross(slug)
      started_ref = ref(false)
      s = request.dynamic(
        id="req_#{slug}",
        retry_delay=5.0,
        prefetch=2,
        {next_track(slug)}
      )
      s = amplify(id="amp_#{slug}", override="liq_normalize_track_gain", 1.0, s)
      s = cross(
        id="xfade_#{slug}",
        duration=default_cross,
        override_duration="liq_cross_duration",
        width=2.0,
        deduplicate=true,
        fun (a, b) -> dj_transition(default_cross, a, b),
        s
      )
      s = limit(id="lim_#{slug}", attack=10.0, release=200.0, ratio=10.0, threshold=-1.5, s)
      s = mksafe(id="safe_#{slug}", s)

      s.on_metadata(synchronous=false, fun (m) -> begin
        has_meta =
          m["radio_track_id"] != "" or
          m["filename"] != "" or
          m["radio_rel_path"] != "" or
          m["artist"] != "" or
          m["title"] != ""
        if has_meta then
          is_first = not started_ref()
          started_ref.set(true)
          report_track(slug, is_first, default_cross, m)
        end
      end)

      clock.assign_new(id="clock_#{slug}", sync="cpu", [s])

      o = output.icecast(
        id="icecast_#{slug}",
        %mp3(bitrate=${toString svcCfg.bitrate}, samplerate=44100, stereo=true),
        host="127.0.0.1",
        port=${toString cfg.ports.icecast},
        user="source",
        password=icecast_password,
        mount=mount,
        name=name,
        description=description,
        url=${builtins.toJSON "https://${svcCfg.publicDomain}"},
        encoding="UTF-8",
        public=false,
        s
      )
      o.on_error(synchronous=true, fun (~restart_in, err) -> begin
        log.important(label="radio-#{slug}", "icecast output error: #{err}; retrying in 3s")
        restart_in(3.0)
      end)
    end

    ${lib.concatMapStringsSep "\n" renderStationCall svcCfg.stations}
  '';

  liquidsoapScript = pkgs.runCommand "radio.liq" { nativeBuildInputs = [ pkgs.liquidsoap ]; } ''
    cat > "$out" <<'LIQ_EOF'
    ${liquidsoapSource}
    LIQ_EOF
    liquidsoap --no-cache --check --strict "$out"
  '';

  backupRadioScript = pkgs.writeShellScript "backup-radio-api" ''
    set -euo pipefail

    src="/var/lib/radio-api/radio.db"
    dst="/var/lib/backup/radio-api/radio.db"
    tmp="/var/lib/backup/radio-api/radio.db.tmp"

    if [[ ! -f "$src" ]]; then
      echo "radio.db not present yet; skipping backup"
      exit 0
    fi

    rm -f "$tmp"
    ${pkgs.sqlite}/bin/sqlite3 "$src" ".timeout 5000" ".backup '$tmp'"
    ${pkgs.sqlite}/bin/sqlite3 "$tmp" "PRAGMA quick_check;" | ${pkgs.gnugrep}/bin/grep -qx "ok"
    chmod 0640 "$tmp"
    mv -f "$tmp" "$dst"
  '';
in
{
  options.homelab.radio = {
    enable = lib.mkEnableOption "Self-hosted multi-station web radio (radio muega)";

    siteName = lib.mkOption {
      type = lib.types.str;
      default = "radio muega";
      description = "Central web radio station brand name exposed to radio-api, Liquidsoap, and Homepage.";
    };

    publicDomain = lib.mkOption {
      type = lib.types.str;
      default = "muega.cc";
      description = "Public hostname served through the Oracle VPS NetBird reverse proxy.";
    };

    bitrate = lib.mkOption {
      type = lib.types.int;
      default = 192;
      description = "MP3 stream bitrate in kbps for all Liquidsoap station outputs.";
    };

    radioDir = lib.mkOption {
      type = lib.types.str;
      default = "/mnt/nas-data/Giannis/Library/Audio/Radio";
      description = "Read-only NAS root directory containing per-station audio subdirectories.";
    };

    stations = lib.mkOption {
      type = lib.types.listOf stationSubmodule;
      default = defaultStations;
      description = "Single-source-of-truth station registry generating stations.json, Liquidsoap outputs, Icecast mounts, and NAS tmpfiles.";
    };
  };

  config = lib.mkIf (cfg.enable && svcCfg.enable) {
    users.groups.radio-api = { };
    users.users.radio-api = {
      isSystemUser = true;
      group = "radio-api";
      extraGroups = [ "users" ];
      description = "Web radio companion API service user";
    };

    homelab.services.radio = {
      name = svcCfg.siteName;
      subdomain = "radio";
      group = "Apps & Data";
      icon = "mdi-radio-#ff2a2a";
      description = "${toString (builtins.length svcCfg.stations)}-Station Web Radio";
      siteMonitor = "http://127.0.0.1:${toString cfg.ports.radioApi}/healthz";
      order = 55;
      extraCaddyConfig = ''
        import radio_routes
      '';
    };

    systemd = {
      tmpfiles.rules = [
        "d ${svcCfg.radioDir} 0775 ${cfg.user} users -"
        "d /var/lib/backup/radio-api 0750 radio-api radio-api -"
      ]
      ++ map (st: "d ${svcCfg.radioDir}/${st.slug} 0775 ${cfg.user} users -") svcCfg.stations;

      services = {
        icecast = {
          description = "Icecast2 local streaming server (${svcCfg.siteName})";
          after = [ "network.target" ];
          wantedBy = [ "multi-user.target" ];
          unitConfig = {
            ConditionFileNotEmpty = "${cfg.secretsDir}/radio-icecast.env";
          };
          serviceConfig = {
            Type = "simple";
            DynamicUser = true;
            RuntimeDirectory = "icecast";
            RuntimeDirectoryMode = "0700";
            LogsDirectory = "icecast";
            LogsDirectoryMode = "0750";
            EnvironmentFile = "${cfg.secretsDir}/radio-icecast.env";
            ExecStartPre = "${icecastRenderScript}";
            ExecStart = "${pkgs.icecast}/bin/icecast -c /run/icecast/icecast.xml";
            Restart = "on-failure";
            RestartSec = "5s";
            NoNewPrivileges = true;
            PrivateTmp = true;
            ProtectSystem = "strict";
            ProtectHome = true;
            ProtectKernelTunables = true;
            ProtectKernelModules = true;
            ProtectControlGroups = true;
            PrivateDevices = true;
            LockPersonality = true;
            RestrictNamespaces = true;
            CapabilityBoundingSet = "";
            RestrictAddressFamilies = [
              "AF_INET"
              "AF_INET6"
              "AF_UNIX"
            ];
          };
        };

        radio-api = {
          description = "Web radio companion API and static frontend (${svcCfg.siteName})";
          after = [
            "network.target"
            "icecast.service"
          ];
          wants = [ "icecast.service" ];
          wantedBy = [ "multi-user.target" ];
          unitConfig = {
            RequiresMountsFor = [ "/mnt/nas-data" ];
            ConditionPathIsMountPoint = "/mnt/nas-data";
            ConditionFileNotEmpty = [
              "${cfg.secretsDir}/radio-internal-token"
              "${cfg.secretsDir}/radio-admin-token"
            ];
          };
          path = [ pkgs.ffmpeg-headless ];
          serviceConfig = {
            Type = "simple";
            User = "radio-api";
            Group = "radio-api";
            UMask = "0027";
            StateDirectory = "radio-api";
            StateDirectoryMode = "0750";
            CacheDirectory = "radio-api";
            CacheDirectoryMode = "0750";
            LoadCredential = [
              "internal-token:${cfg.secretsDir}/radio-internal-token"
              "admin-token:${cfg.secretsDir}/radio-admin-token"
            ];
            ProtectSystem = "strict";
            ProtectHome = true;
            ProtectKernelTunables = true;
            ProtectKernelModules = true;
            ProtectControlGroups = true;
            PrivateDevices = true;
            LockPersonality = true;
            RestrictNamespaces = true;
            CapabilityBoundingSet = "";
            RestrictAddressFamilies = [
              "AF_INET"
              "AF_INET6"
              "AF_UNIX"
            ];
            TemporaryFileSystem = "/mnt/nas-data:ro";
            BindReadOnlyPaths = [ svcCfg.radioDir ];
            NoNewPrivileges = true;
            PrivateTmp = true;
            Restart = "on-failure";
            RestartSec = "5s";
            ExecStart = lib.concatStringsSep " " [
              "${radioApi}/bin/radio-api"
              "--listen=127.0.0.1:${toString cfg.ports.radioApi}"
              "--stations-config=${stationsJson}"
              "--radio-dir=${svcCfg.radioDir}"
              "--state-dir=/var/lib/radio-api"
              "--cache-dir=/var/cache/radio-api"
              "--frontend-dir=${radioFrontend}"
              "--icecast-url=http://127.0.0.1:${toString cfg.ports.icecast}/status-json.xsl"
              "--ntfy-url=http://127.0.0.1:${toString cfg.ports.ntfy}/radio-reports"
              "--ffmpeg-path=${pkgs.ffmpeg-headless}/bin/ffmpeg"
              "--ffprobe-path=${pkgs.ffmpeg-headless}/bin/ffprobe"
              "--party-max-per-ip=12"
              "--party-max-global=15"
            ];
          };
        };

        liquidsoap = {
          description = "Liquidsoap ${toString (builtins.length svcCfg.stations)}-station audio playout engine (${svcCfg.siteName})";
          after = [
            "icecast.service"
            "radio-api.service"
          ];
          wants = [
            "icecast.service"
            "radio-api.service"
          ];
          wantedBy = [ "multi-user.target" ];
          unitConfig = {
            RequiresMountsFor = [ "/mnt/nas-data" ];
            ConditionPathIsMountPoint = "/mnt/nas-data";
            ConditionFileNotEmpty = "${cfg.secretsDir}/radio-liquidsoap.env";
          };
          environment = {
            HOME = "/var/cache/liquidsoap";
            XDG_CACHE_HOME = "/var/cache/liquidsoap";
          };
          serviceConfig = {
            Type = "simple";
            DynamicUser = true;
            SupplementaryGroups = [ "users" ];
            CacheDirectory = "liquidsoap";
            CacheDirectoryMode = "0700";
            EnvironmentFile = "${cfg.secretsDir}/radio-liquidsoap.env";
            ProtectSystem = "strict";
            ProtectHome = true;
            ProtectKernelTunables = true;
            ProtectKernelModules = true;
            ProtectControlGroups = true;
            PrivateDevices = true;
            LockPersonality = true;
            RestrictNamespaces = true;
            CapabilityBoundingSet = "";
            RestrictAddressFamilies = [
              "AF_INET"
              "AF_INET6"
              "AF_UNIX"
            ];
            TemporaryFileSystem = "/mnt/nas-data:ro";
            BindReadOnlyPaths = [ svcCfg.radioDir ];
            NoNewPrivileges = true;
            PrivateTmp = true;
            Restart = "on-failure";
            RestartSec = "5s";
            ExecStart = "${pkgs.liquidsoap}/bin/liquidsoap ${liquidsoapScript}";
          };
        };

        # Run strictly via backup-radio-api.timer (02:30), never automatically on boot
        backup-radio-api = {
          description = "Online SQLite backup of radio-api database";
          wantedBy = [ ];
          serviceConfig = {
            Type = "oneshot";
            User = "radio-api";
            Group = "radio-api";
            UMask = "0027";
            NoNewPrivileges = true;
            PrivateTmp = true;
            ProtectSystem = "strict";
            ProtectHome = true;
            ProtectKernelTunables = true;
            ProtectKernelModules = true;
            ProtectControlGroups = true;
            PrivateDevices = true;
            LockPersonality = true;
            RestrictNamespaces = true;
            CapabilityBoundingSet = "";
            ReadWritePaths = [
              "/var/lib/radio-api"
              "/var/lib/backup/radio-api"
            ];
            ExecStart = "${backupRadioScript}";
          };
        };
      };

      timers.backup-radio-api = {
        description = "Daily online SQLite backup for radio-api";
        wantedBy = [ "timers.target" ];
        timerConfig = {
          OnCalendar = "*-*-* 02:30:00";
          Persistent = true;
        };
      };
    };
  };
}
