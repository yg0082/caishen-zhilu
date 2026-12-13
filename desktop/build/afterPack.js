'use strict';

// Linux 上没有 wine/rcedit，用纯 JS 的 resedit 给 exe 换图标和版本信息，
// 否则桌面/开始菜单快捷方式会显示默认 Electron 图标。
const fs = require('fs');
const path = require('path');
const ResEdit = require('resedit');

exports.default = async function afterPack(context) {
  if (context.electronPlatformName !== 'win32') return;
  const exeName = context.packager.appInfo.productFilename + '.exe';
  const exePath = path.join(context.appOutDir, exeName);
  const icoPath = path.join(__dirname, 'icon.ico');

  const exe = ResEdit.NtExecutable.from(fs.readFileSync(exePath));
  const res = ResEdit.NtExecutableResource.from(exe);

  const iconFile = ResEdit.Data.IconFile.from(fs.readFileSync(icoPath));
  ResEdit.Resource.IconGroupEntry.replaceIconsForResource(
    res.entries, 1, 1033, iconFile.icons.map((i) => i.data));

  const versionInfos = ResEdit.Resource.VersionInfo.fromEntries(res.entries);
  if (versionInfos.length > 0) {
    const vi = versionInfos[0];
    vi.setStringValues({ lang: 1033, codepage: 1200 }, {
      ProductName: '财神指路',
      FileDescription: '财神指路',
      CompanyName: '财神指路',
      LegalCopyright: '财神指路',
      OriginalFilename: exeName,
      InternalName: '财神指路',
    });
    vi.setFileVersion(4, 1, 0, 0);
    vi.setProductVersion(4, 1, 0, 0);
    vi.outputToResourceEntries(res.entries);
  }

  res.outputResource(exe);
  fs.writeFileSync(exePath, Buffer.from(exe.generate()));
  console.log('[afterPack] exe icon/version patched:', exePath);
};
