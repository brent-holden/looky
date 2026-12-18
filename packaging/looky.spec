# Built by packaging/build-rpm.sh (which passes the version):
#   rpmbuild -bb --define "looky_version X.Y.Z" --define "looky_src DIR" looky.spec
Name:           looky
Version:        %{looky_version}
Release:        1%{?dist}
Summary:        Browse and install themes from gnome-look.org
License:        GPL-3.0-or-later
URL:            https://github.com/brent-holden/looky
BuildArch:      noarch

BuildRequires:  desktop-file-utils
Requires:       python3
Requires:       python3-gobject
Requires:       gtk4
Requires:       libadwaita
Requires:       libarchive
Requires:       polkit
# login screen themes are built with glib-compile-resources
Recommends:     /usr/bin/glib-compile-resources
Recommends:     gnome-shell-extension-user-theme

%description
Browse icon, cursor, GTK and GNOME Shell themes from gnome-look.org with
preview screenshots, and install and apply them with one click. Also
handles boot menu (GRUB), boot splash (Plymouth) and login screen (GDM)
themes, asking for an administrator password for those.

%prep

%build

%install
%{looky_src}/packaging/stage.sh %{buildroot}
desktop-file-validate %{buildroot}%{_datadir}/applications/io.github.brent_holden.Looky.desktop

%files
%license %{_datadir}/licenses/looky/LICENSE
%{_bindir}/looky
%{_datadir}/looky/
%{_datadir}/applications/io.github.brent_holden.Looky.desktop
%{_datadir}/icons/hicolor/scalable/apps/io.github.brent_holden.Looky.svg
%{_datadir}/metainfo/io.github.brent_holden.Looky.metainfo.xml

%changelog
* %{looky_date} Brent Holden <brent.holden@gmail.com> - %{looky_version}-1
- Looky %{looky_version}; see https://github.com/brent-holden/looky/releases
