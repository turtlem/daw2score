-- Riffdesk (formerly daw2score): open the score writer on the current REAPER project (Windows and macOS).
-- Install: in REAPER, Actions > Show action list > New action > Load ReaScript..., pick this file.
--   Windows: it is in the Riffdesk install folder, subfolder "reaper".
--   macOS: it is on the Riffdesk disk image; Riffdesk.app must be in /Applications or ~/Applications.
-- Assign it a shortcut or a toolbar button if you like.

local function dir_of(path) return path:match("^(.*)[\\/]") end
local function msg(text) reaper.ShowMessageBox(text, "Riffdesk", 0) end

local _, rpp = reaper.EnumProjects(-1)
if rpp == nil or rpp == "" then
  msg("Save the project first: Riffdesk reads the saved .rpp file.")
  return
end
if reaper.IsProjectDirty(0) == 1 then
  local r = reaper.ShowMessageBox("The project has unsaved changes. Save before exporting?", "Riffdesk", 3)
  if r == 2 then return end          -- cancel
  if r == 6 then reaper.Main_SaveProject(0, false) end
end

if reaper.GetOS():match("^Win") then
  local script = debug.getinfo(1, "S").source:gsub("^@", "")
  local here = dir_of(dir_of(script))
  local lad = os.getenv("LOCALAPPDATA") or ""
  local pf = os.getenv("ProgramFiles") or ""
  local candidates = {
    here .. "\\Riffdesk.exe",                                    -- script left in the install folder
    lad .. "\\Programs\\Riffdesk\\Riffdesk.exe",
    lad .. "\\Programs\\daw2score\\Riffdesk.exe",                -- upgraded from daw2score: same folder
    pf .. "\\Riffdesk\\Riffdesk.exe",
    pf .. "\\daw2score\\Riffdesk.exe",
    here .. "\\daw2score.exe",                                   -- older daw2score versions
    lad .. "\\Programs\\daw2score\\daw2score.exe",
    pf .. "\\daw2score\\daw2score.exe",
  }
  for _, exe in ipairs(candidates) do
    if reaper.file_exists(exe) then
      reaper.ExecProcess('"' .. exe .. '" "' .. rpp .. '"', -1)  -- -1: do not wait
      return
    end
  end
  msg("Riffdesk.exe not found. Reinstall Riffdesk, or load this script from its install folder.")
else
  local home = os.getenv("HOME") or ""
  local candidates = {
    { "/Applications/Riffdesk.app", "Riffdesk" }, { home .. "/Applications/Riffdesk.app", "Riffdesk" },
    { "/Applications/daw2score.app", "daw2score" }, { home .. "/Applications/daw2score.app", "daw2score" },
  }
  for _, c in ipairs(candidates) do
    if reaper.file_exists(c[1] .. "/Contents/MacOS/" .. c[2]) then
      reaper.ExecProcess('/usr/bin/open -n -a "' .. c[1] .. '" --args "' .. rpp .. '"', -1)
      return
    end
  end
  msg("Riffdesk.app not found in /Applications or ~/Applications.")
end
