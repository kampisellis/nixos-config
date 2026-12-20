{
  config,
  lib,
  pkgs,
  ...
}:

let
  cfg = config.homelab;

  enabledServices = lib.filterAttrs (_: svc: svc.enable) cfg.services;

  renderHandle =
    key: svc:
    let
      body =
        if svc.extraCaddyConfig != null then
          svc.extraCaddyConfig
        else if svc.redirect != null then
          "redir ${svc.redirect} permanent"
        else
          "reverse_proxy ${svc.upstream}";
    in
    ''
      @${key} host ${svc.subdomain}.${cfg.domain}
      handle @${key} {
        ${body}
      }
    '';

  generatedHandles = lib.concatStringsSep "\n\n" (lib.mapAttrsToList renderHandle enabledServices);

  invalidServices = lib.attrNames (
    lib.filterAttrs (
      _: svc: svc.upstream == null && svc.redirect == null && svc.extraCaddyConfig == null
    ) enabledServices
  );

  enabledSubdomains = lib.mapAttrsToList (_: svc: svc.subdomain) enabledServices;

  duplicateSubdomains = lib.unique (
    lib.filter (sub: lib.count (s: s == sub) enabledSubdomains > 1) enabledSubdomains
  );

  radioMountPaths = lib.concatMapStringsSep " " (st: st.mount) cfg.radio.stations;
in
{
  config = lib.mkIf cfg.enable {
    assertions = [
      {
        assertion = invalidServices == [ ];
        message = "homelab.services entries must set at least one of upstream, redirect, or extraCaddyConfig: ${lib.concatStringsSep ", " invalidServices}";
      }
      {
        assertion = duplicateSubdomains == [ ];
        message = "homelab.services has duplicate subdomains among enabled services: ${lib.concatStringsSep ", " duplicateSubdomains}";
      }
    ];

    services.caddy = {
      enable = true;

      # To update this hash after bumping nixpkgs or the Cloudflare plugin tag:
      # 1. Set hash = lib.fakeHash;
      # 2. Run `just build homelab` and copy the `got: sha256-...` value here.
      package = pkgs.caddy.withPlugins {
        plugins = [ "github.com/caddy-dns/cloudflare@v0.2.4" ];
        hash = "sha256-tubXIDCJnO2mvdnPlZclwDhNGaeeYLSt7lnni3+pXDo=";
      };

      environmentFile = "${cfg.secretsDir}/caddy.env";

      globalConfig = ''
        email ${cfg.email}
        admin 127.0.0.1:${toString cfg.ports.caddyAdmin}
        servers {
          protocols h1 h2
        }
      ''
      + lib.optionalString cfg.radio.enable ''
        servers :${toString cfg.ports.radioPublic} {
          protocols h1 h2
          trusted_proxies static ${cfg.ips.netbirdProxy}/32
        }
      '';

      extraConfig = lib.optionalString cfg.radio.enable ''
        (radio_routes) {
          header {
            Content-Security-Policy "default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; style-src 'self'; img-src 'self' data: blob:; media-src 'self'; connect-src 'self'; font-src 'self'; object-src 'none'; base-uri 'self'; frame-ancestors 'none'"
            ?X-Content-Type-Options "nosniff"
            ?Referrer-Policy "strict-origin-when-cross-origin"
          }

          @radio_internal path /api/internal /api/internal/*
          handle @radio_internal {
            respond "Forbidden" 403
          }

          @radio_listen path ${radioMountPaths}
          handle @radio_listen {
            reverse_proxy http://127.0.0.1:${toString cfg.ports.icecast} {
              flush_interval -1
              header_down -Server
              transport http {
                dial_timeout 5s
                response_header_timeout 10s
                keepalive off
              }
            }
          }

          @radio_listen_invalid {
            path /listen /listen/*
            not path ${radioMountPaths}
          }
          handle @radio_listen_invalid {
            respond "Not Found" 404
          }

          @radio_events path /api/events
          handle @radio_events {
            reverse_proxy http://127.0.0.1:${toString cfg.ports.radioApi} {
              flush_interval -1
              header_up X-Real-IP {client_ip}
            }
          }

          @radio_party path /api/party /api/party/*
          handle @radio_party {
            reverse_proxy http://127.0.0.1:${toString cfg.ports.radioApi} {
              flush_interval -1
              header_up X-Real-IP {client_ip}
            }
          }

          handle {
            reverse_proxy http://127.0.0.1:${toString cfg.ports.radioApi} {
              header_up X-Real-IP {client_ip}
            }
          }
        }
      '';

      virtualHosts = {
        # Plain HTTP listener for the Hugo static site consumed by the external VPS over NetBird
        ":${toString cfg.ports.staticSite}" = {
          extraConfig = ''
            encode zstd gzip
            root * /var/lib/kampisellis-site/site
            file_server
          '';
        };

        "${cfg.domain}, www.${cfg.domain}, cv.${cfg.domain}" = {
          extraConfig = ''
            tls {
              dns cloudflare {env.CLOUDFLARE_API_TOKEN}
              resolvers 1.1.1.1 8.8.8.8
            }
            header {
              X-Content-Type-Options "nosniff"
              Referrer-Policy "strict-origin-when-cross-origin"
            }
            @redirect host www.${cfg.domain} cv.${cfg.domain}
            redir @redirect https://${cfg.domain}{uri} permanent
            encode zstd gzip
            root * /var/lib/kampisellis-site/site
            file_server
          '';
        };

        "*.${cfg.domain}" = {
          extraConfig = ''
            tls {
              dns cloudflare {env.CLOUDFLARE_API_TOKEN}
              resolvers 1.1.1.1 8.8.8.8
            }

            # "?" only sets a header when the upstream did not already send it (avoids duplicates)
            header {
              X-Robots-Tag "noindex, nofollow, noarchive"
              ?X-Content-Type-Options "nosniff"
              ?Referrer-Policy "strict-origin-when-cross-origin"
            }

            @blocked {
              not client_ip private_ranges ${cfg.subnets.netbird}
            }
            handle @blocked {
              respond "Forbidden" 403
            }

            ${generatedHandles}

            handle {
              respond "Service not configured" 404
            }
          '';
        };
      }
      // lib.optionalAttrs cfg.radio.enable {
        # Plain HTTP listener for the public web radio consumed by the Oracle VPS NetBird proxy over wt0
        ":${toString cfg.ports.radioPublic}" = {
          extraConfig = ''
            route {
              header {
                X-Robots-Tag "noindex, nofollow, noai, noimageai"
                -Server
                -Via
              }

              @bad_bots header_regexp User-Agent "(?i)(GPTBot|OAI-SearchBot|ChatGPT-User|ClaudeBot|Claude-Web|anthropic-ai|CCBot|Bytespider|Amazonbot|Meta-ExternalAgent|FacebookBot|PerplexityBot|PetalBot|AhrefsBot|SemrushBot|MJ12bot|DotBot|BLEXBot|DataForSeoBot|Scrapy|Diffbot|ImagesiftBot|Barkrowler|ZoominfoBot|SeekportBot|YandexBot|Baiduspider|nikto|sqlmap|masscan|zgrab|nuclei|wpscan|dirbuster|gobuster|acunetix|nessus)"
              respond @bad_bots "Forbidden" 403

              @probe_paths path *.php /.env /.env.* /.git* /wp-admin* /wp-login* /xmlrpc.php /phpmyadmin* /phpMyAdmin*
              respond @probe_paths "Not Found" 404

              @radio_admin path /api/admin /api/admin/*
              respond @radio_admin "Forbidden" 403

              handle {
                import radio_routes
              }
            }
          '';
        };
      };
    };

    systemd = {
      tmpfiles.rules = [
        "d /var/lib/kampisellis-site 0755 caddy caddy -"
        "d /var/lib/kampisellis-site/site 0755 ${cfg.user} users -"
      ];

      services = {
        kampisellis-site-hugo = {
          description = "Watch and build kampisellis.com Hugo site from NAS";
          wantedBy = [ "multi-user.target" ];
          after = [ "local-fs.target" ];
          unitConfig = {
            RequiresMountsFor = "/mnt/nas-data";
            ConditionPathExists = "/mnt/nas-data/Giannis/Apps/Site/hugo.toml";
          };
          path = [ pkgs.dart-sass ];
          serviceConfig = {
            Type = "simple";
            User = cfg.user;
            Group = "users";
            UMask = "0022";
            CacheDirectory = "kampisellis-hugo";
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
            ReadWritePaths = [
              "/var/lib/kampisellis-site/site"
              "-/mnt/nas-data/Giannis/Apps/Site/resources"
            ];
            ExecStart = lib.concatStringsSep " " [
              (lib.getExe pkgs.hugo)
              "--watch"
              "--noBuildLock"
              "--source /mnt/nas-data/Giannis/Apps/Site"
              "--destination /var/lib/kampisellis-site/site"
              "--cacheDir /var/cache/kampisellis-hugo"
              "--cleanDestinationDir"
              "--minify"
            ];
          };
        };
      };
    };
  };
}
