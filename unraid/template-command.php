<?php
// Print the `docker run` command that Unraid's Docker tab makes from a template.
// Run on the Unraid host: php template-command.php /boot/config/.../my-andvari.xml
// update_container cannot start andvari: it pulls the image first, and andvari:latest
// is built on the host, in no registry. This uses the same xmlToCommand instead.
$docroot = "/usr/local/emhttp";
$_SERVER["REQUEST_URI"] = "";
require_once "$docroot/webGui/include/Wrappers.php";
extract(parse_plugin_cfg("dynamix", true));
require_once "$docroot/plugins/dynamix.docker.manager/include/DockerClient.php";
$var = parse_ini_file("/var/local/emhttp/var.ini");
$custom = DockerUtil::custom();
$subnet = DockerUtil::network($custom);
$cpus = DockerUtil::cpus();
[$cmd, $name, $repo] = xmlToCommand($argv[1]);
echo str_replace("/docker create ", "/docker run -d ", $cmd), PHP_EOL;
